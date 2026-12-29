"""The fleet server (#51 Phase 2): ``/fleet/mcp``, every machine this token may use, in three tools.

Claude Code reads ``.mcp.json`` only at session start, so a machine added to a project reaches no
running session as a new server. This server's tools never change, so ``sync-configs`` writes it
once per project; after that a machine is usable the moment the manifest and key store hold it:

- ``ListMachines()``: the machines this token may use, with OS, reachability and version.
- ``MachineTools(machine)``: that machine's tools with their schemas.
- ``Call(machine, tool, arguments)``: one tool call; its result comes back as the machine gave it.
  ``override_rig_lease`` is the emergency reason of the rig lease (#165), passed on as its header.

**There is no second access path.** ``Call`` and ``MachineTools`` are a fastmcp ``Client`` speaking
to ``Gateway.handle`` in-process with the consumer's own bearer token, exactly as if the consumer
had called ``/<machine>/mcp``: same allow-list and ``unexpose`` kill switch, same body cap, key
swap, stale-connection retry and access-log lines. The checks in :meth:`FleetEndpoint._admit` only
give a clear error (and an audit line) without opening a session; ``handle`` decides again. An alias
(#162) becomes the machine's name FIRST (:class:`_Target`): access, log, counter and measurement
windows never see it, and a text for the caller holds the name the caller gave. ``handle`` also
flags and counts each request for the measurement gate (#151); only ``ListMachines`` reads each box's
public ``/health`` itself, so it reports those reads through ``Gateway.contact``.

``httpx2.ASGITransport`` buffers: the machine's reply is held in memory until the call ends, and
progress notifications do not reach the consumer. That is the cost of the single path; a tool
result is one message either way. Replies are capped, one and all together (``_ReplyBudget``),
because the unit's ``MemoryMax`` is 512 MB and an uncapped FileDownload would take every project's
gateway down.

Outside the tools, :meth:`FleetEndpoint.__call__` keeps the gateway's decision order (401, then
413, no body read before the token is known) and writes one access-log line per request. The
log holds the rpc method and the fleet tool's name, never ``arguments``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx2
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.dependencies import get_http_request
from mcp.types import CallToolRequest, CallToolRequestParams, CallToolResult
from pydantic import TypeAdapter
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from remoteos.errors import failure, redact_fastmcp_argument_logs
from remoteos.gateway.client_transport import client_mounts
from remoteos.gateway.probe import (
    STATE_OK,
    STATE_UNREACHABLE,
    ProbeResult,
    gather_probes,
    probe_version,
)
from remoteos.gateway.registry import FLEET_SERVER, is_valid_machine_name
from remoteos.gateway.rig_override import OVERRIDE_HEADER, encode_reason
from remoteos.mcp_sse import allow_large_replies

if TYPE_CHECKING:
    from remoteos.gateway.app import Gateway

logger = logging.getLogger("remoteos.gateway.fleet")

FLEET_MCP_PATH = f"/{FLEET_SERVER}/mcp"
_INTERNAL_BASE = "http://gateway.internal"  # never dialled: the transport is in-process
_RESERVATION_KEY = "remoteos.fleet.reservation"  # in the ASGI scope of a /fleet/mcp request
_ENTRY_KEY = "remoteos.fleet.entry"  # likewise: that request's access-log entry

# ListMachines must answer even when half the fleet is down: probes run in parallel, and each is
# cut off here. A box that answers later reads as unreachable for this one listing.
PROBE_BOUND_SECONDS = 4.0
_PROBE_TIMEOUT = httpx2.Timeout(connect=3.0, read=3.0, write=3.0, pool=3.0)
# A reply costs about 10 times its size on the wire at peak (the transport's buffer, the parsed
# model, the serialised copy; measured in the #51 review), against MemoryMax=512M with ~95 MB at
# rest. The budget holds a reply's bytes until the consumer has it, so these are real bounds.
MAX_REPLY_BYTES = 20 * 1024 * 1024
MAX_BUFFERED_BYTES = 32 * 1024 * 1024
# A consumer that stops reading must not hold its share of the budget for good.
SEND_TIMEOUT_SECONDS = 60.0
# MachineTools is a quick question; a box that goes silent after initialize gets no hour.
_TOOLS_TIMEOUT_SECONDS = 30.0
# A session to a machine that accepts the connection and then says nothing.
_INIT_TIMEOUT_SECONDS = 30.0
# Above UPSTREAM_TIMEOUT.read (3700 s), so the gateway's own error is what the caller sees.
_CALL_TIMEOUT_SECONDS = 3760.0

# #180: a session that moves a file by base64-encoding it into FileUpload by hand spends an hour on
# a 200 KB file. Both the instructions and the Call description name the command that does it.
_COPY_A_FILE = (
    " To copy a file to or from a machine, run `remoteos-call --project <p> <machine> put <local> <remote>`"
    " or `remoteos-call --project <p> <machine> get <remote> <local>` in a shell (any size, sha256-checked,"
    " atomic; <p> is this project's name, or leave out --project inside the project's folder). Never"
    " base64-encode a file into FileUpload by hand. A machine on 0.7.0.dev85 or later can also pull an"
    ' https URL itself: Call(machine, "FileFetch", {"url": ..., "path": ..., "sha256": ...}).'
)

_INSTRUCTIONS = (
    "The machines of the remoteos fleet this token may use. ListMachines shows them, MachineTools"
    " shows one machine's tools, Call runs one. Use this for a machine that has no server of its"
    " own in this session (it was added after the session started); a machine with its own"
    " server is the same machine, with typed tools."
    + _COPY_A_FILE
)

# Debug logging of these prints whole JSON-RPC messages, which hold tool arguments and results.
_PAYLOAD_LOGGERS = ("mcp", "fastmcp", "httpcore2", "sse_starlette")

_CALL_RESULT = TypeAdapter(CallToolResult)


def keep_arguments_out_of_the_logs() -> None:
    """Never below INFO, and never louder than the level the gateway was started with."""
    redact_fastmcp_argument_logs()
    level = max(logging.INFO, logging.getLogger().getEffectiveLevel())
    for name in _PAYLOAD_LOGGERS:
        logging.getLogger(name).setLevel(level)


class _ReplyTooLarge(Exception):
    pass


@dataclass
class _ReplyBudget:
    """The bytes of machine replies this gateway holds right now, across all fleet calls."""

    used: int = 0


@dataclass
class _Reservation:
    """What one consumer request took from the budget. ``FleetEndpoint.__call__`` gives it back
    when that request's response has gone out: the buffer, the parsed result and the serialised
    copy all live until then, long after the machine's reply has ended."""

    held: int = 0


class _ReplyCap:
    """ASGI wrapper: stops a reply at ``MAX_REPLY_BYTES``, or when all replies together would pass
    ``MAX_BUFFERED_BYTES``, instead of buffering it to the end."""

    def __init__(self, app: ASGIApp, budget: _ReplyBudget, reservation: _Reservation) -> None:
        self.app = app
        self.budget = budget
        self.reservation = reservation
        self.refused: str | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        size = 0

        async def capped_send(message: Message) -> None:
            nonlocal size
            chunk = len(message.get("body", b""))
            if size + chunk > MAX_REPLY_BYTES:
                self.refused = f"the reply is over {MAX_REPLY_BYTES} bytes, too large for the fleet server"
            elif self.budget.used + chunk > MAX_BUFFERED_BYTES:
                self.refused = "the fleet server holds too many large replies right now, try again"
            if self.refused is not None:
                raise _ReplyTooLarge
            size += chunk
            self.budget.used += chunk
            self.reservation.held += chunk
            await send(message)

        await self.app(scope, receive, capped_send)


@dataclass(frozen=True)
class _Target:
    """The machine one tool call is about, resolved once (#162)."""

    asked: str  # what the caller gave, a name or an alias: the only name in a refusal's text
    name: str  # the machine's own name: what access, the log and the session use


def _failure_text(machine: str, exc: Exception, statuses: list[int], cap: _ReplyCap) -> str:
    if cap.refused is not None:
        return f"Machine {machine!r}: {cap.refused}"
    if statuses and statuses[-1] in (401, 403):
        return f"Machine {machine!r} rejected the gateway's key (a stale key: `remoteos-gateway check` repairs it)"
    return f"Machine {machine!r}: {str(exc) or type(exc).__name__}"


class FleetEndpoint:
    """The ASGI app at ``/fleet/mcp``: the fleet FastMCP app behind the gateway's request handling."""

    def __init__(self, gateway: Gateway) -> None:
        keep_arguments_out_of_the_logs()
        allow_large_replies()  # our own caps below decide, not the SDK's 1 MiB
        self.gateway = gateway
        self.budget = _ReplyBudget()
        self.machine_app = Starlette(routes=[Route("/{machine}/mcp", gateway.handle, methods=["POST", "DELETE"])])
        self.mcp = self._build_server()
        # stateless + SSE answers, like the machines (Gateway._send_upstream). The bearer token is
        # the gate here; the Host/Origin guard is for unauthenticated local servers.
        self.http = self.mcp.http_app(
            path=FLEET_MCP_PATH, stateless_http=True, json_response=False, host_origin_protection=False
        )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with self.http.router.lifespan_context(self.http):
            yield

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        gateway = self.gateway
        entry = gateway.begin(FLEET_SERVER, request.method)
        registry, _ = gateway.config.snapshot()
        denied = gateway.authenticate(request, entry, registry)
        if denied is None:
            read = await gateway.read_rpc(request, entry)
            denied = read if isinstance(read, JSONResponse) else None
        if denied is not None:
            await denied(scope, receive, send)
            return
        body, _ = read
        replay: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay_receive() -> Message:
            return replay.pop() if replay else await receive()

        status: int | None = None
        reservation = _Reservation()
        scope[_RESERVATION_KEY] = reservation
        scope[_ENTRY_KEY] = entry

        async def tracked_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await asyncio.wait_for(send(message), SEND_TIMEOUT_SECONDS)

        try:
            await self.http(scope, replay_receive, tracked_send)
        finally:
            self.budget.used -= reservation.held
            gateway.finish(entry, status, _outcome(status))

    # -- the tools --------------------------------------------------------------------------

    def _build_server(self) -> FastMCP:
        server = FastMCP("remoteos-fleet", instructions=_INSTRUCTIONS)

        @server.tool(name="ListMachines", annotations={"readOnlyHint": True})
        async def list_machines() -> list[dict[str, Any]]:
            """The machines this token may use: name, aliases, reachable, os, hostname, version.

            A machine that is down is listed with reachable=false; the list never waits for it.
            """
            return await self._list_machines()

        @server.tool(name="MachineTools", annotations={"readOnlyHint": True})
        async def machine_tools(machine: str) -> list[dict[str, Any]]:
            """The tools of *machine* (its name or an alias), each with its description and inputSchema."""
            target, authorization = self._admit(machine, "MachineTools")
            async with self._session(target, authorization) as client:
                tools = await asyncio.wait_for(client.list_tools(), _TOOLS_TIMEOUT_SECONDS)
            return [
                {"name": tool.name, "description": tool.description, "inputSchema": tool.input_schema}
                for tool in tools
            ]

        @server.tool(name="Call")
        async def call(
            machine: str,
            tool: str,
            arguments: dict[str, Any] | None = None,
            override_rig_lease: str | None = None,
        ) -> CallToolResult:
            """Run *tool* on *machine* (its name or an alias) with *arguments*. The result is the
            machine's own: text, images and structured content pass through, and a tool's failure stays a tool error.

            Copying a file: run `remoteos-call --project <p> <machine> put <local> <remote>` or
            `remoteos-call --project <p> <machine> get <remote> <local>` in a shell instead (any size,
            sha256-checked, atomic). Never base64-encode a file into FileUpload by hand.

            A broadcast box that another project has reserved refuses the call and names the holder: wait
            for the release. Only in an emergency, give the reason in *override_rig_lease* (it is logged)."""
            target, authorization = self._admit(machine, "Call")
            async with self._session(target, authorization, override_rig_lease) as client:
                # Not client.call_tool_mcp: its SDK path validates the result with a tools/list
                # AFTER the tool ran, so a box that fails that second step turns a finished call
                # into an error, and the caller runs it again. The result is the machine's anyway.
                request = CallToolRequest(params=CallToolRequestParams(name=tool, arguments=arguments or {}))
                return await client.session.send_request(
                    request, _CALL_RESULT, request_read_timeout_seconds=_CALL_TIMEOUT_SECONDS
                )

        return server

    def _refusal(self, consumer: str | None, target: _Target) -> tuple[int, str, str] | None:
        """Why *consumer* may not use *target* now: (status, outcome, message), or None. In the
        gateway's order, not allowed before not exposed: a consumer cannot probe what exists."""
        registry, _ = self.gateway.config.snapshot()
        if consumer is None or consumer not in registry.consumers:  # revoked while on its way
            return 401, "denied_unknown_token", "Unauthorized"
        if not is_valid_machine_name(target.name) or target.name not in registry.consumers[consumer].machines:
            return 403, "denied_not_allowed", f"Machine {target.asked!r} is not allowed for this token"
        if target.name not in registry.exposed:
            return 404, "denied_unexposed", f"Machine {target.asked!r} is not available"
        return None

    def _consumer(self, authorization: str | None) -> str | None:
        registry, _ = self.gateway.config.snapshot()
        return self.gateway.identify(authorization, registry)

    def _admit(self, machine: str, tool: str) -> tuple[_Target, str]:
        """The machine that *machine* means and the consumer's ``Authorization`` value, or a tool error."""
        target = _Target(asked=machine, name=self.gateway.config.canonical_name(machine))
        authorization = get_http_request().headers.get("authorization")
        consumer = self._consumer(authorization)
        refusal = self._refusal(consumer, target)
        if refusal is None and authorization is not None:
            return target, authorization
        status, outcome, message = refusal or (401, "denied_unknown_token", "Unauthorized")
        if consumer is not None:
            self.gateway.record_refusal(consumer, target.name, tool, status, outcome)
        raise failure(message)

    def _http_client(self, cap: _ReplyCap, on_status, **kwargs: Any) -> httpx2.AsyncClient:
        """What the MCP client speaks through: ``Gateway.handle``, in-process."""
        kwargs.pop("follow_redirects", None)  # a redirect from a machine is not followed

        async def record(response: httpx2.Response) -> None:
            on_status(response.status_code)

        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=cap),
            follow_redirects=False,
            event_hooks={"response": [record]},
            **kwargs,
        )

    @asynccontextmanager
    async def _session(
        self, target: _Target, authorization: str, override: str | None = None
    ) -> AsyncIterator[Client]:
        statuses: list[int] = []
        cap = _ReplyCap(self.machine_app, self.budget, get_http_request().scope[_RESERVATION_KEY])
        transport = StreamableHttpTransport(
            f"{_INTERNAL_BASE}/{target.name}/mcp",
            headers={
                "Authorization": authorization,
                **({OVERRIDE_HEADER: encode_reason(override)} if override else {}),
            },
            httpx_client_factory=functools.partial(self._http_client, cap, statuses.append),
        )
        client = Client(transport, timeout=_CALL_TIMEOUT_SECONDS, init_timeout=_INIT_TIMEOUT_SECONDS, mode="legacy")
        try:
            async with client:
                yield client
        except Exception as exc:
            logger.warning("fleet call to machine %r failed: %s", target.name, type(exc).__name__)
            # A 401 from Gateway.handle itself: the consumer lost the machine since _admit.
            refusal = self._refusal(self._consumer(authorization), target)
            raise failure(refusal[2] if refusal else _failure_text(target.asked, exc, statuses, cap)) from None

    async def _list_machines(self) -> list[dict[str, Any]]:
        request = get_http_request()
        consumer = self._consumer(request.headers.get("authorization"))
        registry, machines = self.gateway.config.snapshot()
        if consumer is None or consumer not in registry.consumers:
            raise failure("Unauthorized")
        names = sorted(
            name for name in registry.consumers[consumer].machines if name in registry.exposed and name in machines
        )
        for name in names:  # these probes do not go through Gateway.handle (#151)
            self.gateway.contact(request.scope[_ENTRY_KEY], name, machines[name].url, registry, running=False)
        async with httpx2.AsyncClient(
            timeout=_PROBE_TIMEOUT, trust_env=False, follow_redirects=False, mounts=client_mounts()
        ) as client:
            results = await gather_probes(_bounded_probe(client, machines[name].url) for name in names)
        return [_listing(name, machines[name].aliases, result) for name, result in zip(names, results)]


def _outcome(status: int | None) -> str:
    if status is None:
        return "client_disconnect"  # no answer started: the consumer left
    if status < 400:
        return "ok"
    return "fleet_refused" if status < 500 else "fleet_error"


async def _bounded_probe(client: httpx2.AsyncClient, url: str) -> ProbeResult:
    try:
        return await asyncio.wait_for(probe_version(client, url), PROBE_BOUND_SECONDS)
    except asyncio.TimeoutError:
        return ProbeResult(STATE_UNREACHABLE, None, "TimeoutError")


def _listing(name: str, aliases: tuple[str, ...], result: ProbeResult) -> dict[str, Any]:
    """One machine for ``ListMachines``. Any HTTP answer means the box is up, even without a
    version: an older server, or a broken /health."""
    return {
        "machine": name,
        "aliases": list(aliases),
        "reachable": result.status is not None,
        "os": result.os,
        "hostname": result.hostname,
        "version": result.detail if result.state == STATE_OK else None,
        "detail": None if result.state == STATE_OK else result.detail,
    }
