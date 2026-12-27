"""``remoteos-call``: run one MCP tool on a fleet machine from a script (#70, part b of #67).

    remoteos-call --list
    remoteos-call linux-stream-snv Shell 'sudo -n true; echo ok' [--timeout 60] [--cwd /tmp]
    remoteos-call linux-stream-snv put ./big.deb /tmp/big.deb   # any size, checked, atomic
    remoteos-call linux-stream-snv get /var/log/syslog ./syslog
    remoteos-call win-resolume-pp GetSystemInfo --json '{}'

The machine's ``url`` and ``Authorization`` header come from an MCP config: ``--config PATH``,
else ``--project NAME`` (``~/.claude/mcp-configs/NAME.mcp.json``, what ``remoteos-gateway
sync-configs`` writes), else ``./.mcp.json``. The token is read from that file only. It never
goes into an argv, an output line or a log record.

A machine with no entry of its own goes through the config's ``fleet`` entry (the gateway's
``/fleet/mcp``, #153): the same tool, wrapped in the fleet's ``Call``, with the same token and
allow-list. A machine's alias (#162) works that way too: sync-configs writes no entry for it. A project
switched to ``fleet_only`` keeps working that way; ``--list`` of a config with no machine entries
asks the fleet's ``ListMachines``. A fleet reply is at most 20 MB, so a
``get`` of a file over about 7 MB needs the machine's own entry.

A broadcast box that another project has reserved refuses the call (the gateway's rig lease, #165: a tool
error, 125, that names the holder). ``--override-rig-lease REASON`` is the emergency way through.

Exit codes:

- ``Shell``: the remote command's exit code (Shell's structured ``exit_code``; from an older
  server ``[Exit code: N]`` in its text, none = 0).
  A code outside 0..255 is reported as 255 (a negative POSIX signal code ``-S`` as 128+S),
  with one ``remoteos-call:`` line on stderr that names the real code.
- 0: put/get/any other tool succeeded.
- 125: the tool itself failed (the MCP result has ``isError``, or the server answered the call
  with a JSON-RPC error), or a put/get size or sha256 check failed.
- 126: the CLI got no result: a missing/broken config, an unknown machine, a refused connection,
  401/403/404/413, no reply in time, a dropped connection, a local file it cannot read/write.
  After a timeout or a dropped connection the remote command MAY have run (or still run).
- 130: interrupted (Ctrl-C); the remote command may still run.
- 141: stdout was closed (a broken pipe, e.g. ``| head``).
- 2: a usage error (click).

The CLI's own failures are always ONE stderr line starting with ``remoteos-call:``; a remote
command that itself exits 125 or 126 prints no such line.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import click

from remoteos import __version__
from remoteos.gateway.registry import (
    MachineSourceError,
    authorization_header,
    is_http_url,
    is_valid_machine_name,
    read_json_file,
)
from remoteos.gateway.rig_override import OVERRIDE_HEADER, encode_reason
from remoteos.mcp_sse import allow_large_replies
from remoteos.taskmanager import declared_runtime

log = logging.getLogger("remoteos.cli_call")

EXIT_TOOL_ERROR = 125
EXIT_NO_CALL = 126
EXIT_INTERRUPTED = 130  # 128 + SIGINT, what a shell reports for Ctrl-C
EXIT_BROKEN_PIPE = 141  # 128 + SIGPIPE, what a shell reports for a writer whose reader went away

# The fleet's MCP names: ``win-…``, ``linux-…``, ``mac-…`` (an http entry with another name, e.g.
# a project's own n8n server, is not a machine this CLI talks to).
_FLEET_NAME_RE = re.compile(r"(?:win|linux|mac)-[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
FLEET_SERVER = "fleet"  # the gateway's fleet entry (gateway/registry.FLEET_SERVER)
_PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # as gateway/manifest.py
# Every wrapped tool's reply starts with the task id (taskmanager.wrap_sync_tool).
_TASK_PREFIX_RE = re.compile(r"\A\[task:[^\]\s]+\] ?")
_EXIT_CODE_RE = re.compile(r"(?:\A|\n)\[Exit code: (-?\d+)\]\Z")
_STDERR_MARK = "[STDERR] "
_NO_OUTPUT = "(no output)"  # ChildOutput.reply() when there is nothing at all
_DOWNLOAD_RE = re.compile(r"\Abase64:(\d+)bytes:", re.ASCII)
_UPLOAD_RE = re.compile(r"\AWritten (\d+) bytes to ", re.ASCII)
_HASH_RE = re.compile(r"\Asha256:([0-9a-f]{64}) (\d+) bytes\Z", re.ASCII)
_RANGE_HASH_RE = re.compile(r"\Asha256:([0-9a-f]{64}) (\d+) bytes of (\d+), modified (-?\d+)\Z", re.ASCII)

SHELL_DEFAULT_TIMEOUT_S = 120  # Shell's own default (#125; tools/shell.py, pinned equal by a test)
DEFAULT_WAIT_S = 300.0  # put/get/--json: how long the client waits for the reply
CONNECT_TIMEOUT_S = 30.0
# One FileUpload call of a put: 2.5 MB is 3.34 MB of base64, under a machine's 4 MiB per request.
PUT_CHUNK_BYTES = 2_500_000
PUT_SUFFIX = ".part"
# One ranged FileDownload of a get (#180): 1 MB is ~1.3 MB of base64, twice in a reply (text and
# structured content). Measured harmless for the Dante audio of a PC whose agent still sends a
# reply in one write (#202), where 4 MB and more are not proven.
GET_CHUNK_BYTES = 1_000_000
# A get checks this much at a time against the machine, right after it was copied (#212): the most one
# ranged FileHash reads (tools/files.py, pinned equal by a test). The gateway lets exactly these two sizes
# through while another project holds the box (gateway/rig_lease.py, also pinned).
GET_BLOCK_BYTES = 16 * 1024 * 1024
# A machine without ranges (older than 0.7.0.dev86) sends a file in one reply. Above this it is not
# asked: such a reply hung an agent and took 20 GB of its PC's memory (#207). The newest agent
# refuses the same size (tools/files.py, pinned equal by a test).
WHOLE_FILE_GET_MAX_BYTES = 32 * 1024 * 1024
# A transfer call that failed for a transport reason is retried this many times in a row (#180);
# the count starts again once the transfer moved forward. The waits between them, in seconds:
TRANSFER_ATTEMPTS = 6
RETRY_BACKOFF_S = (1, 2, 4, 8, 16)
# Libraries whose loggers the CLI silences: their DEBUG lines carry tool arguments and replies,
# and any line they print would land in the remote command's stderr stream.
_LIBRARY_LOGGERS = ("fastmcp", "mcp", "httpx2", "httpcore2")


class CallFailed(Exception):
    """A failure with its exit code and ONE line for stderr (never the token)."""

    def __init__(self, code: int, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        # no tool result for a transport reason (a bad line): a put/get may try that call again
        self.retryable = retryable


# -- the config ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Machine:
    name: str
    url: str
    authorization: str | None = field(default=None, repr=False)  # "Bearer <token>": never printed
    via_fleet: bool = False  # url is the gateway's /fleet/mcp: each tool goes through its Call
    rig_override: str | None = None  # the reason to override another project's rig lease (#165)

    def override_header(self) -> dict[str, str]:
        """For the machine's own url at the gateway (``.../<name>/mcp``) only: at a direct url nothing
        checks a lease, and nothing would take the header out."""
        if self.rig_override is None or self.via_fleet or not self._is_gateway_url():
            return {}
        return {OVERRIDE_HEADER: encode_reason(self.rig_override)}

    def _is_gateway_url(self) -> bool:
        return urlsplit(self.url).path.rstrip("/").endswith(f"/{self.name}/mcp")


def config_path(config: Path | None, project: str | None, cwd: Path | None = None) -> Path:
    """``--config``, else ``--project`` (``~/.claude/mcp-configs/NAME.mcp.json``), else ``./.mcp.json``."""
    if config is not None:
        return config.expanduser()
    if project is not None:
        return Path.home() / ".claude" / "mcp-configs" / f"{project}.mcp.json"
    return (cwd or Path.cwd()) / ".mcp.json"


def load_servers(path: Path) -> dict:
    """The ``mcpServers`` object of the config at *path* (the gateway's reader: never echoes content)."""
    if not path.exists():
        raise CallFailed(EXIT_NO_CALL, f"no MCP config at {path} (use --config PATH or --project NAME)")
    try:
        data = read_json_file(path, "the MCP config")
    except MachineSourceError as exc:
        raise CallFailed(EXIT_NO_CALL, str(exc)) from None
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise CallFailed(EXIT_NO_CALL, f"the MCP config {path} has no mcpServers object")
    return servers


def _usable(entry: object) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("url"), str) and is_http_url(entry["url"])


def fleet_machines(servers: dict) -> list[str]:
    """The fleet machine names in a config, sorted: ``win-``/``linux-``/``mac-`` entries with an http(s) url."""
    return sorted(name for name, entry in servers.items() if _FLEET_NAME_RE.fullmatch(name) and _usable(entry))


def fleet_entry(servers: dict) -> dict | None:
    """The config's gateway ``fleet`` entry (an http(s) url ending in ``/fleet/mcp``), or None."""
    entry = servers.get(FLEET_SERVER)
    if _usable(entry) and entry["url"].rstrip("/").endswith(f"/{FLEET_SERVER}/mcp"):
        return entry
    return None


def resolve_machine(servers: dict, name: str, path: Path) -> Machine:
    fleet = fleet_entry(servers)
    if is_valid_machine_name(name) and name not in servers and fleet is not None:
        # no entry of its own: the fleet entry; the gateway decides whether this token may use it.
        # Any valid name, not only win-/linux-/mac-: it may be an alias (#162)
        return Machine(name=name, url=fleet["url"], authorization=authorization_header(fleet), via_fleet=True)
    if not _FLEET_NAME_RE.fullmatch(name) or name not in servers:
        known = ", ".join(fleet_machines(servers)) or "none"
        raise CallFailed(EXIT_NO_CALL, f"unknown machine {name!r} in {path} (known: {known})")
    entry = servers[name]
    if not _usable(entry):
        raise CallFailed(EXIT_NO_CALL, f"machine {name!r} in {path} has no valid http(s) url")
    # the gateway's own reading: any spelling of the header name, the last one wins
    return Machine(name=name, url=entry["url"], authorization=authorization_header(entry))


# -- the replies ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ShellReply:
    stdout: str
    stderr: str
    exit_code: int
    exact: bool = False  # the streams as the command wrote them (structured), not parsed from text


def strip_task_prefix(text: str) -> str:
    return _TASK_PREFIX_RE.sub("", text, count=1)


def parse_shell_reply(text: str) -> ShellReply:
    """Split Shell's reply (``ChildOutput.reply()``) back into stdout, stderr and the exit code.

    The reply is ``stdout``, then ``\\n[STDERR] <stderr>`` (non-empty stderr), then
    ``\\n[Exit code: N]`` (N != 0), stripped as a whole, ``(no output)`` when empty. Plain text
    cannot round-trip everything (README "Scripts: remoteos-call"): the split is at the FIRST
    ``[STDERR]`` marker, a final ``[Exit code: N]`` line the command printed itself reads as its
    exit code, a literal ``(no output)`` reads as nothing, and the strip loses leading whitespace
    of stdout and trailing whitespace of the last part.
    """
    exit_code = 0
    match = _EXIT_CODE_RE.search(text)
    if match:
        exit_code = int(match.group(1))
        text = text[: match.start()]
    if text == _NO_OUTPUT:
        return ShellReply("", "", exit_code)
    if text.startswith(_STDERR_MARK):  # no stdout at all (the strip removed the newline)
        return ShellReply("", text[len(_STDERR_MARK) :].rstrip("\n"), exit_code)
    stdout, mark, stderr = text.partition("\n" + _STDERR_MARK)
    return ShellReply(stdout.rstrip("\n"), stderr.rstrip("\n") if mark else "", exit_code)


def shell_reply(result) -> ShellReply:
    """Shell's structured fields; a server without them (older than 0.7.0.dev43) gets the parser."""
    fields = getattr(result, "structured_content", None)
    if isinstance(fields, dict):
        stdout, stderr, code = fields.get("stdout"), fields.get("stderr"), fields.get("exit_code")
        if isinstance(stdout, str) and isinstance(stderr, str) and type(code) is int:
            return ShellReply(stdout, stderr, code, exact=True)
    return parse_shell_reply(result_text(result))


def process_exit_code(remote: int) -> int:
    """The remote exit code as a process exit code (0..255)."""
    if 0 <= remote <= 255:
        return remote
    if -127 <= remote < 0:  # POSIX Popen: killed by signal -remote, the shell's 128+S convention
        return 128 - remote
    return 255  # a Windows 32-bit code (4294967295 = exit -1) or anything else out of range


def result_text(result) -> str:
    """The text blocks of a ``CallToolResult``, joined; other blocks are named, never dumped.

    The task manager puts ``[task:<id>] `` in front of the FIRST text block, which is not always
    the first block (Snapshot: the image comes first), and adds a text block holding only the
    prefix when there is none (taskmanager.wrap_sync_tool). That prefix is removed here, once,
    and a block left empty by it is dropped.
    """
    parts = []
    prefix_seen = False
    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            if not prefix_seen:
                prefix_seen = True
                text = strip_task_prefix(text)
                if not text:
                    continue
            parts.append(text)
        else:
            parts.append(f"[{getattr(block, 'type', 'content')} block: {getattr(block, 'mime_type', None) or '?'}]")
    return "\n".join(parts)


# -- the call ------------------------------------------------------------------------------


def _scrub(text: str, machine: Machine) -> str:
    """Remove the token from any text before it is shown (exception messages may echo a request)."""
    if machine.authorization:
        text = text.replace(machine.authorization, "<authorization>")
        token = machine.authorization.split(" ", 1)[-1]
        if token:
            text = text.replace(token, "<token>")
    return text


def _innermost(exc: BaseException) -> BaseException:
    """The first leaf of an (anyio) exception group, else the deepest cause."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    seen = set()
    while exc.__cause__ is not None and id(exc) not in seen:
        seen.add(id(exc))
        exc = exc.__cause__
        while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
            exc = exc.exceptions[0]
    return exc


def _links(exc: BaseException) -> list[BaseException]:
    """Every link from *exc* down to ``_innermost(exc)`` (a group = its first member), outermost first.

    The reason is read from ANY link, not only the deepest: which library's class ends the chain is
    not stable (exceptiongroup 1.3.2 made httpcore2's error the ``__cause__`` of httpx2's, #130 CI).
    """
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        if isinstance(current, BaseExceptionGroup) and current.exceptions:
            current = current.exceptions[0]
        else:
            current = current.__cause__
    return chain


_HTTP_REASONS = {
    401: "authentication refused (401): the token in the config is not accepted",
    403: "not allowed (403): this project's token may not reach this machine",
    404: "not found (404): the gateway does not expose this machine",
    # the machine's MCP transport takes 4 MiB per request (mcp DEFAULT_MAX_REQUEST_BODY_SIZE), the
    # gateway 16 MiB (gateway/app.py MAX_BODY_BYTES): the machine's limit is the one a put meets
    413: "request too large (413): a machine takes at most 4 MiB per request",
}


class _HttpErrors:
    """An httpx response hook: the first HTTP error status of a POST (an MCP request) of the call.

    The MCP SDK turns a non-2xx answer to a request into a JSON-RPC error with a fixed text
    ("Server returned an error response"), so the status (401, 403, 413) is read here instead.
    """

    def __init__(self) -> None:
        self.status: int | None = None

    async def __call__(self, response) -> None:
        if response.status_code >= 400 and self.status is None and response.request.method == "POST":
            self.status = response.status_code


def _transport_failure(exc: BaseException, machine: Machine, status: int | None = None) -> CallFailed:
    """One stderr line for a call that produced no tool result (exit 126)."""
    import httpcore2
    import httpx2
    from mcp.shared.exceptions import MCPError
    from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT

    leaf = _innermost(exc)
    links = _links(exc)

    def first(kinds) -> BaseException | None:
        return next((link for link in links if isinstance(link, kinds)), None)

    mcp_error = first(MCPError)
    http_error = first(httpx2.HTTPStatusError)
    if http_error is not None:  # the raised status wins over the hook's record, as before
        status = http_error.response.status_code
    if status is not None:
        reason = _HTTP_REASONS.get(status, f"HTTP {status}")
    elif first((httpx2.TimeoutException, httpcore2.TimeoutException, TimeoutError)) is not None or (
        mcp_error is not None and mcp_error.code == REQUEST_TIMEOUT
    ):
        reason = "timed out waiting for the reply (the command may still run)"
    elif mcp_error is not None and mcp_error.code == CONNECTION_CLOSED:
        # a dropped stream, the gateway's upstream read timeout, a reply over MAX_REPLY_EVENT_BYTES
        reason = f"connection closed before the reply (the command may have run): {mcp_error.message}"
    elif first((httpx2.ConnectError, httpcore2.ConnectError)) is not None:
        reason = "cannot connect (connection refused or host unreachable)"
    else:
        detail = str(leaf).splitlines()[0] if str(leaf) else ""
        reason = f"{type(leaf).__name__}: {detail}" if detail else type(leaf).__name__
    # a refusal (401/403/404/413) stays refused; anything else that left no result may pass next time
    retryable = status is None or status >= 500
    return CallFailed(
        EXIT_NO_CALL, _scrub(f"{machine.name}: {reason} ({_display_url(machine.url)})", machine), retryable
    )


def _protocol_failure(exc: BaseException, machine: Machine) -> CallFailed | None:
    """A JSON-RPC error the server itself answered (HTTP 200) to the tool call: exit 125.

    None when the failure is not such an answer (a timeout, a dropped connection: exit 126).
    """
    from mcp.shared.exceptions import MCPError
    from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT

    leaf = _innermost(exc)
    if isinstance(leaf, MCPError) and leaf.code not in (REQUEST_TIMEOUT, CONNECTION_CLOSED):
        return CallFailed(EXIT_TOOL_ERROR, _scrub(f"{machine.name}: {leaf.message}", machine))
    return None


def _display_url(url: str) -> str:
    """The url without a query string or userinfo (neither should hold a secret, but never show one)."""
    parts = urlsplit(url)  # resolve_machine let only is_http_url() urls through: this cannot raise
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname or ''}{port}{parts.path}"


def _allow_large_replies() -> None:
    """``mcp_sse.allow_large_replies``, with an SDK that does not fit as a usage failure."""
    try:
        allow_large_replies()
    except RuntimeError as exc:
        raise CallFailed(EXIT_NO_CALL, str(exc)) from None


def _quiet_library_logging() -> None:
    """Silence the libraries' own loggers (fastmcp configures its stderr handler at import)."""
    import fastmcp  # noqa: F401 - imported first: its import sets the fastmcp logger's level

    for name in _LIBRARY_LOGGERS:
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)


def prepare_process() -> None:
    """The CLI's two process-wide settings, made once by ``main`` before a call (never by a
    library function, so an in-process caller of ``call_tool`` keeps its own logging and SDK)."""
    _quiet_library_logging()
    _allow_large_replies()


async def call_tool(machine: Machine, tool: str, arguments: dict, wait_s: float):
    """One ``tools/call`` on *machine*; returns fastmcp's ``CallToolResult`` (``is_error`` set, not raised)."""
    import httpx2
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    http_errors = _HttpErrors()

    def http_client(headers=None, timeout=None, auth=None, **_ignored) -> httpx2.AsyncClient:
        # fastmcp's default client (redirects off: the SDK follows same-origin ones itself), plus
        # the status hook, and trust_env off like the gateway's own clients: no HTTP(S)_PROXY may
        # carry the bearer elsewhere, no ~/.netrc may add credentials.
        client = httpx2.AsyncClient(
            headers=headers,
            auth=auth,
            timeout=timeout or httpx2.Timeout(CONNECT_TIMEOUT_S, read=wait_s),
            trust_env=False,
        )
        client.event_hooks["response"].append(http_errors)
        return client

    headers = {"Authorization": machine.authorization} if machine.authorization else {}
    headers.update(machine.override_header())
    transport = StreamableHttpTransport(machine.url, headers=headers, httpx_client_factory=http_client)
    # "legacy" = the plain initialize handshake every fleet machine (old and new fastmcp) and the
    # gateway's own probe use; "auto" would first probe server/discover on every call.
    client = Client(transport, timeout=wait_s, init_timeout=CONNECT_TIMEOUT_S, mode="legacy")
    log.debug("calling %s on %s", tool, machine.name)  # never the arguments, never the token
    connected = False
    try:
        async with client:
            connected = True
            if machine.via_fleet:
                wrapped = {"machine": machine.name, "tool": tool, "arguments": arguments}
                if machine.rig_override is not None:
                    wrapped["override_rig_lease"] = machine.rig_override
                result = await client.call_tool("Call", wrapped, raise_on_error=False, timeout=wait_s)
                refused = _fleet_refusal(result, machine)
                if refused is not None:
                    raise refused
                return result
            return await client.call_tool(tool, arguments, raise_on_error=False, timeout=wait_s)
    except CallFailed:
        raise
    except Exception as exc:  # no tool result exists
        log.debug("call to %s failed: %s", machine.name, type(exc).__name__)
        answered = _protocol_failure(exc, machine) if connected and http_errors.status is None else None
        raise (answered or _transport_failure(exc, machine, http_errors.status)) from None


def _fleet_refusal(result, machine: Machine) -> CallFailed | None:
    """A fleet ``Call`` error that the gateway raised itself (not allowed, not available,
    unreachable, unauthorized): no tool ran, so it is 126 like the machine url's 403/404/503.
    The machine's own tool errors come back as its result and stay 125."""
    if not getattr(result, "is_error", False):
        return None
    text = result_text(result)
    if text == "Unauthorized" or text.startswith(f"Machine {machine.name!r}"):
        # the gateway's 503 text (gateway/unreachable.py): the box may answer the next try
        unreachable = " is unreachable through the gateway" in text
        return CallFailed(EXIT_NO_CALL, f"{machine.name} (through fleet): {text}", retryable=unreachable)
    return None


def fleet_listing(entry: dict, wait_s: float = CONNECT_TIMEOUT_S) -> list[str]:
    """The machine names the fleet's ``ListMachines`` gives this token."""
    machine = Machine(name=FLEET_SERVER, url=entry["url"], authorization=authorization_header(entry))
    result = asyncio.run(_list_through_fleet(machine, wait_s))
    if result.is_error:
        raise CallFailed(EXIT_NO_CALL, f"fleet ListMachines: {result_text(result)}")
    rows = (getattr(result, "structured_content", None) or {}).get("result")
    if not isinstance(rows, list):
        raise CallFailed(EXIT_NO_CALL, "fleet ListMachines gave no machine list")
    return sorted(row["machine"] for row in rows if isinstance(row, dict) and isinstance(row.get("machine"), str))


async def _list_through_fleet(machine: Machine, wait_s: float):
    return await call_tool(machine, "ListMachines", {}, wait_s)


def _run(machine: Machine, tool: str, arguments: dict, wait_s: float):
    return asyncio.run(call_tool(machine, tool, arguments, wait_s))


def _tool_failed(result) -> CallFailed:
    return CallFailed(EXIT_TOOL_ERROR, result_text(result))


def _echo(text: str, err: bool = False, nl: bool = True) -> None:
    """Print remote text unchanged: ``color=True`` keeps ANSI escapes click strips off a pipe."""
    click.echo(text, err=err, color=True, nl=nl)


def run_shell(machine: Machine, command: str, timeout: int, cwd: str | None) -> int:
    arguments: dict = {"command": command, "timeout": timeout}
    if cwd:
        arguments["cwd"] = cwd
    # the client waits as long as the server's own stale-task sweep allows the call
    result = _run(machine, "Shell", arguments, declared_runtime(arguments))
    if result.is_error:
        raise _tool_failed(result)
    reply = shell_reply(result)
    if reply.stdout:
        _echo(reply.stdout, nl=not reply.exact)
    if reply.stderr:
        _echo(reply.stderr, err=True, nl=not reply.exact)
    code = process_exit_code(reply.exit_code)
    if code != reply.exit_code:
        _echo(f"remoteos-call: remote exit code {reply.exit_code}, reported as {code}", err=True)
    return code


def _fsync_directory(directory: Path) -> None:
    """Make the rename durable. A directory that cannot be opened or synced is logged, not fatal:
    the file itself is complete and in place."""
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        log.debug("directory fsync skipped: %s", type(exc).__name__)


def write_atomically(path: Path, data: bytes) -> None:
    """Write *data* to *path* like ``cp`` would, but never as a half-written file.

    A symlink is written through (its target is replaced), but only after the KERNEL followed it
    (``os.stat``), so ``fs.protected_symlinks`` still refuses a link another user planted in a
    sticky directory, and a dangling link is refused like GNU ``cp`` does. An existing file keeps
    its mode; a new one is created ``0o666`` minus the umask (the kernel applies it). The data goes
    to a fsynced temp file in the same directory, renamed over the target, and the directory is
    fsynced.
    """
    target, mode = write_target(path)
    # a long name stays under NAME_MAX (255) with the temp file's 18 extra characters
    tmp = target.parent / f".{target.name[:200]}.{secrets.token_hex(6)}.part"
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    except OSError as exc:
        raise CallFailed(EXIT_NO_CALL, f"cannot write into {target.parent}: {exc.strerror}") from None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise CallFailed(EXIT_NO_CALL, f"cannot write {path}: {exc.strerror}") from None
    move_into_place(tmp, target, mode, path)


def write_target(path: Path) -> tuple[Path, int | None]:
    """The real file *path* names and its mode (None for a new file), with ``cp``'s checks."""
    try:
        mode = os.stat(path).st_mode & 0o7777  # follows a symlink in the kernel, with its checks
    except FileNotFoundError:
        if path.is_symlink():
            raise CallFailed(EXIT_NO_CALL, f"not writing through dangling symlink {path}") from None
        mode = None
    except OSError as exc:
        raise CallFailed(EXIT_NO_CALL, f"cannot write {path}: {exc.strerror}") from None
    return Path(os.path.realpath(path)), mode


def move_into_place(tmp: Path, target: Path, mode: int | None, shown: Path) -> None:
    """fsync *tmp*, give it the old file's *mode*, rename it over *target*, fsync the directory."""
    try:
        with tmp.open("r+b") as handle:
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise CallFailed(EXIT_NO_CALL, f"cannot write {shown}: {exc.strerror}") from None
    _fsync_directory(target.parent)


def run_tool(machine: Machine, tool: str, arguments: dict, wait_s: float) -> int:
    result = _run(machine, tool, arguments, wait_s)
    if result.is_error:
        raise _tool_failed(result)
    text = result_text(result)
    if text:
        _echo(text)
    return 0


# -- the command ---------------------------------------------------------------------------


def _parse_json_arguments(raw: str) -> dict:
    try:
        arguments = json.loads(raw)
    except ValueError as exc:
        raise click.UsageError(f"--json is not valid JSON ({exc})") from None
    if not isinstance(arguments, dict):
        raise click.UsageError("--json must be a JSON object")
    return arguments


def plan(
    tool: str, args: tuple[str, ...], timeout: int | None, cwd: str | None, json_args: str | None
) -> Callable[[Machine], int]:
    """Check the command line's shape BEFORE the config is read; returns the call to make.

    A usage error is exit 2 whatever the config holds, and nothing is called.
    """
    wait = DEFAULT_WAIT_S if timeout is None else float(timeout)
    if cwd == "":
        raise click.UsageError("--cwd must not be empty")
    if json_args is not None:
        if args or cwd is not None:
            raise click.UsageError("--json carries all of the tool's arguments: no positional arguments, no --cwd")
        arguments = _parse_json_arguments(json_args)
        if timeout is None:  # a call that declares its runtime (Shell timeout, Wait seconds) gets it
            wait = max(wait, declared_runtime(arguments) or 0.0)
        return lambda machine: run_tool(machine, tool, arguments, wait)
    if tool == "Shell":
        if len(args) != 1:
            raise click.UsageError("Shell takes exactly one COMMAND (quote it; `--` before one starting with -)")
        shell_timeout = SHELL_DEFAULT_TIMEOUT_S if timeout is None else timeout
        return lambda machine: run_shell(machine, args[0], shell_timeout, cwd)
    if cwd is not None:
        raise click.UsageError("--cwd applies to Shell only")
    if tool == "put":
        if len(args) != 2:
            raise click.UsageError("put takes exactly two paths: LOCAL REMOTE")
        return lambda machine: run_put(machine, Path(args[0]), args[1], wait)
    if tool == "get":
        if len(args) != 2:
            raise click.UsageError("get takes exactly two paths: REMOTE LOCAL")
        return lambda machine: run_get(machine, args[0], Path(args[1]), wait)
    if args:
        raise click.UsageError(f"{tool}: pass its arguments with --json '{{...}}'")
    return lambda machine: run_tool(machine, tool, {}, wait)


def _check_options(machine, tool, project, list_machines, timeout, cwd, json_args, override) -> None:
    if project is not None and not _PROJECT_RE.fullmatch(project):
        raise click.UsageError(f"invalid project name {project!r}")
    if override is not None and not override.strip():
        raise click.UsageError("--override-rig-lease needs a reason")
    if list_machines:
        if machine or tool or any(option is not None for option in (timeout, cwd, json_args, override)):
            raise click.UsageError("--list takes no MACHINE, TOOL, --timeout, --cwd, --json or --override-rig-lease")
    elif not machine or not tool:
        raise click.UsageError("MACHINE and TOOL are required (or --list)")


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("machine", required=False)
@click.argument("tool", required=False)
@click.argument("args", nargs=-1)
@click.option("--config", type=click.Path(dir_okay=False, path_type=Path), help="The MCP config to read.")
@click.option("--project", help="Read ~/.claude/mcp-configs/PROJECT.mcp.json.")
@click.option("--list", "list_machines", is_flag=True, help="List the fleet machines in the config.")
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    help="Shell: the command's timeout in seconds (default 120). put/get/--json: how long to wait (default 300).",
)
@click.option("--cwd", help="Shell: the remote working directory.")
@click.option("--json", "json_args", help="The tool's arguments as a JSON object (any tool).")
@click.option(
    "--override-rig-lease",
    "override",
    metavar="REASON",
    help="Emergency only: run on a broadcast box although another project has reserved it. The reason is logged.",
)
@click.version_option(__version__, prog_name="remoteos-call")
def main(machine, tool, args, config, project, list_machines, timeout, cwd, json_args, override) -> None:
    """Run TOOL on MACHINE over MCP: Shell COMMAND, put LOCAL REMOTE, get REMOTE LOCAL, or TOOL --json.

    Exit codes: Shell = the remote exit code; 0 = success; 125 = the tool failed; 126 = no result
    (config, unknown machine, connection, auth, timeout); 130 = interrupted; 141 = broken pipe;
    2 = usage.
    """
    if config is not None and project is not None:
        raise click.UsageError("--config and --project are exclusive")
    _check_options(machine, tool, project, list_machines, timeout, cwd, json_args, override)
    call = None if list_machines else plan(tool, args, timeout, cwd, json_args)
    target = None  # the resolved machine: its token is scrubbed from any unexpected message
    try:
        path = config_path(config, project)
        if call is None:
            servers = load_servers(path)
            names = fleet_machines(servers)
            fleet = fleet_entry(servers)
            if not names and fleet is not None:  # fleet_only: only the gateway knows the machines
                prepare_process()
                names = sorted(set(names) | set(fleet_listing(fleet)))
            for name in names:
                _echo(name)
            code = 0
        else:
            target = replace(resolve_machine(load_servers(path), machine, path), rig_override=override)
            if override is not None and not target.via_fleet and not target.override_header():
                _echo(
                    f"remoteos-call: --override-rig-lease was not sent: the url of {target.name} does not end in"
                    f" /{target.name}/mcp, as the gateway's do",
                    err=True,
                )
            prepare_process()
            code = call(target)
        sys.stdout.flush()  # a closed pipe surfaces here, inside the handler, not at exit
    except CallFailed as failure:
        _echo(f"remoteos-call: {failure.message}", err=True)
        code = failure.code
    except BrokenPipeError:
        # the reader went away: silence the interpreter's own flush at exit, report like a shell
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError) as exc:  # no real file descriptor behind stdout
            log.debug("stdout not redirected after the broken pipe: %s", type(exc).__name__)
        code = EXIT_BROKEN_PIPE
    except KeyboardInterrupt:  # click would print "Aborted!" and exit 1, a remote exit 1's code
        _echo("remoteos-call: interrupted (the remote command may still run)", err=True)
        code = EXIT_INTERRUPTED
    except Exception as exc:  # never a traceback (it could carry a request), never exit 1
        log.debug("unexpected failure: %s", type(exc).__name__)
        _echo(f"remoteos-call: unexpected {_unexpected_text(exc, target)}", err=True)
        code = EXIT_NO_CALL
    sys.exit(code)


def _unexpected_text(exc: BaseException, machine: Machine | None) -> str:
    """``<Type>: <first line of the message>``, the token scrubbed: a bug report a user can act on."""
    lines = str(exc).splitlines()
    text = f"{type(exc).__name__}: {lines[0]}" if lines and lines[0] else type(exc).__name__
    return _scrub(text, machine) if machine is not None else text


# put and get live in cli_transfer (#180); imported last, it reads this module's names at call time
from remoteos.cli_transfer import run_get, run_put  # noqa: E402

if __name__ == "__main__":
    # `python -m remoteos.cli_call` runs this file as __main__, a second module next to the
    # imported remoteos.cli_call that cli_transfer uses: its CallFailed would be another class, and
    # main's `except CallFailed` would miss a put/get failure. Run the imported module's main.
    from remoteos.cli_call import main as _imported_main

    _imported_main()
