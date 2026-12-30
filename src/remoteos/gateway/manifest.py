"""The project manifest (#51): which project reaches which machines, and where its config lives.

``~/.config/remoteos-gateway/projects.toml`` on dev1::

    [gateway]
    url = "http://100.104.8.125:8796"

    [projects.camera-box]
    host = "dev1"                                    # where the project's sessions run
    account = "newlevel"                             # whose ~/.claude it is
    config = "~/.claude/mcp-configs/camera-box.mcp.json"
    machines = ["win-stream-snv", "linux-cam1"]

    [projects.remoteos-mcp]                          # debugs machines when the gateway is down
    host = "dev1"
    account = "newlevel"
    config = "~/.claude/mcp-configs/remoteos-mcp.mcp.json"
    mode = "direct"
    machines = ["win-stream-snv", "linux-cam1"]

Adding a machine or a project = one line here + ``remoteos-gateway sync-configs``. ``~`` in
``config`` is the home of ``account`` on ``host``. ``mode = "direct"`` writes the machine
keys themselves, so it is allowed only for the gateway's own account (``sync.py`` checks).
``fleet_only = true`` (gateway mode only, #153) gives the project the ``fleet`` server alone: no
per-machine entries, the same allow-list (``machines``).
A project lists at least one machine; to take a project off, remove its table.
``aliases = ["new-name"]`` gives a project further names (#228), for a rename: the rig lease is its own
under each of them. They give no access and no token.

An optional table names the rig lease and the boxes it covers (#165, ``rig_lease.py``)::

    [rig_lease]
    url = "http://lease-host:8890/rig-lease.json"

    copy_mb_per_s = 5                                # optional: the pace of a file copy, 0 = none

    [rig_lease.machines]                             # <resource in the lease> = "<machine>"
    strih-snv = "linux-strih-snv"

While another project holds such a box, the gateway refuses a tool call to it, except the small reads
of a file copy, which it paces (#212). No table = off. A
``direct`` project reaches these boxes through the gateway too, so the rule has no way around it.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import os
import posixpath
import re
import stat
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from remoteos.gateway import fileops
from remoteos.gateway.registry import (
    RegistryError,
    file_signature,
    is_http_url,
    is_valid_machine_name,
    validate_consumer_name,
)

DEFAULT_MANIFEST_PATH = Path.home() / ".config" / "remoteos-gateway" / "projects.toml"
DEFAULT_GATEWAY_URL = "http://100.104.8.125:8796"  # dev1's tailscale address + the gateway port

MODE_GATEWAY = "gateway"
MODE_DIRECT = "direct"

_PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
_ACCOUNT_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_GATEWAY_URL_RE = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]+")

_RESOURCE_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # as the lease's own resource table spells them

_TOP_KEYS = frozenset({"gateway", "projects", "rig_lease"})
_RIG_LEASE_KEYS = frozenset({"url", "machines", "copy_mb_per_s"})
DEFAULT_COPY_MB_PER_S = 5.0
# Slower, the pause after one 16 MiB hash comes near the 300 s a client waits for a call
_MIN_COPY_MB_PER_S = 0.1
_GATEWAY_KEYS = frozenset({"url"})
_PROJECT_KEYS = frozenset({"host", "account", "config", "machines", "mode", "fleet_only", "aliases"})
_REQUIRED = ("host", "account", "config", "machines")


def is_valid_host(value: str) -> bool:
    return bool(_HOST_RE.fullmatch(value))


def is_valid_account(value: str) -> bool:
    return bool(_ACCOUNT_RE.fullmatch(value))


class ManifestError(Exception):
    """The manifest is missing, unreadable or invalid."""


@dataclass(frozen=True)
class Project:
    name: str
    host: str
    account: str
    config: str
    machines: tuple[str, ...]
    mode: str = MODE_GATEWAY
    fleet_only: bool = False
    aliases: tuple[str, ...] = ()  # further names, for a rename (#228): only the rig lease asks for them

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)

    @property
    def consumer(self) -> str:
        """The gateway consumer this project's sessions authenticate as."""
        return f"{self.name}@{self.host}"


@dataclass(frozen=True)
class RigLeaseTable:
    url: str
    machines: dict[str, str]  # the lease's resource -> the machine's name
    copy_mb_per_s: float = DEFAULT_COPY_MB_PER_S  # MB = 1,000,000 bytes; 0 = no copy passes (#212)


@dataclass(frozen=True)
class Manifest:
    gateway_url: str
    projects: dict[str, Project]
    rig_lease: RigLeaseTable | None = None
    client_machines: frozenset[str] = frozenset()  # in client mode (#226): known from the key store, not the file

    def machine_url(self, machine: str) -> str:
        return f"{self.gateway_url}/{machine}/mcp"

    def routed(self, project: Project) -> tuple[str, ...]:
        """The machines *project* reaches through the gateway: all of them, or of a direct project
        the rig boxes (#165) and the machines in client mode (#226), which have no address of their own."""
        if project.mode == MODE_GATEWAY:
            return project.machines
        rig = set(self.rig_lease.machines.values()) if self.rig_lease is not None else set()
        return tuple(machine for machine in project.machines if machine in rig | self.client_machines)


class ManifestFile:
    """The manifest as a running gateway follows it: read again only when the file has changed."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._signature: object = object()  # never equal to a real one: the first read loads it

    def changed(self) -> Manifest | None:
        """The manifest when it changed since the last good read, else None. A missing file is an
        empty manifest. One that cannot be used raises, now and at every call until it can be."""
        signature = file_signature(self.path)
        if signature == self._signature:
            return None
        manifest = load_manifest(self.path) if signature else Manifest(DEFAULT_GATEWAY_URL, {})
        self._signature = signature
        return manifest


def load_manifest(path: Path) -> Manifest:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ManifestError(
            f"no manifest at {path} — write one (README 'MCP gateway (dev1)': one [projects.<name>] per project)"
        ) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"cannot read manifest {path}: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"manifest {path} is not valid TOML: {exc}") from exc
    return parse_manifest(data, path)


def parse_manifest(data: dict, source: object = "manifest") -> Manifest:
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ManifestError(
            f"{source}: unknown top-level keys {sorted(unknown)} (use [gateway], [projects.<name>] and [rig_lease])"
        )
    gateway = data.get("gateway", {})
    if not isinstance(gateway, dict) or set(gateway) - _GATEWAY_KEYS:
        raise ManifestError(f"{source}: [gateway] may only set url")
    gateway_url = gateway.get("url", DEFAULT_GATEWAY_URL)
    if not isinstance(gateway_url, str) or not _GATEWAY_URL_RE.fullmatch(gateway_url.rstrip("/")):
        raise ManifestError(f"{source}: [gateway] url must be http(s)://host[:port], got {gateway_url!r}")
    projects_raw = data.get("projects", {})
    if not isinstance(projects_raw, dict):
        raise ManifestError(f"{source}: projects must be tables: [projects.<name>]")

    projects: dict[str, Project] = {}
    files: dict[tuple[str, str, str], str] = {}
    for name, raw in projects_raw.items():
        project = projects[name] = _parse_project(name, raw, source)
        where = (project.host, project.account, _same_file_key(project.account, project.config))
        if where in files:
            raise ManifestError(f"{source}: projects {files[where]!r} and {name!r} write the same config file")
        files[where] = name
    _refuse_shared_names(projects, source)
    rig_lease = _parse_rig_lease(data["rig_lease"], source) if "rig_lease" in data else None
    return Manifest(gateway_url=gateway_url.rstrip("/"), projects=projects, rig_lease=rig_lease)


def _refuse_shared_names(projects: dict[str, Project], source: object) -> None:
    """An alias is one project's alone, in any case as the lease compares them (#228)."""
    names = {name.casefold(): name for name in projects}
    for project in projects.values():
        for alias in project.aliases:
            other = names.setdefault(alias.casefold(), project.name)
            if other != project.name or alias.casefold() == project.name.casefold():
                where = f"{source}: [projects.{project.name}]"
                raise ManifestError(f"{where} alias {alias!r} is already a name of {other!r}")


def _parse_rig_lease(raw: object, source: object) -> RigLeaseTable:
    where = f"{source}: [rig_lease]"
    if not isinstance(raw, dict):
        raise ManifestError(f"{where} must be a table")
    if set(raw) - _RIG_LEASE_KEYS:
        raise ManifestError(f"{where} has unknown keys {sorted(set(raw) - _RIG_LEASE_KEYS)}")
    url, machines = raw.get("url"), raw.get("machines")
    if not isinstance(url, str) or not is_http_url(url) or "@" in urlsplit(url).netloc:
        raise ManifestError(f"{where} url must be an http(s) url without a login")  # never repeated
    if (
        not isinstance(machines, dict)
        or not machines
        or not all(_RESOURCE_RE.fullmatch(resource) for resource in machines)
        or not all(isinstance(m, str) and is_valid_machine_name(m) for m in machines.values())
    ):
        raise ManifestError(f'{where} machines must be a table of <lease resource> = "<machine name>"')
    if len(set(machines.values())) != len(machines):
        raise ManifestError(f"{where} machines names a machine twice")
    pace = raw.get("copy_mb_per_s", DEFAULT_COPY_MB_PER_S)
    if (
        isinstance(pace, bool)
        or not isinstance(pace, (int, float))
        or not (pace == 0 or _MIN_COPY_MB_PER_S <= pace <= 1000)  # also refuses nan and inf
    ):
        raise ManifestError(f"{where} copy_mb_per_s must be 0 (no copies) or {_MIN_COPY_MB_PER_S} to 1000")
    return RigLeaseTable(url=url, machines=dict(machines), copy_mb_per_s=float(pace))


def _same_file_key(account: str, config: str) -> str:
    """One spelling per file, for the duplicate check: ``/home/<account>/x`` (``/root/x`` for
    root) is ``~/x``, and ``.`` / ``..`` / doubled slashes are folded. Symlinks on another host
    cannot be resolved here; two spellings through a symlink are the owner's to avoid."""
    path = posixpath.normpath(config)
    home = "/root" if account == "root" else f"/home/{account}"
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home) :]
    return path


def _parse_project(name: str, raw: object, source: object) -> Project:
    where = f"{source}: [projects.{name}]"
    if not _PROJECT_RE.fullmatch(name):
        raise ManifestError(f"{source}: invalid project name {name!r}: use letters, digits and . _ -")
    if not isinstance(raw, dict):
        raise ManifestError(f"{where} must be a table")
    unknown = set(raw) - _PROJECT_KEYS
    if unknown:
        raise ManifestError(f"{where} has unknown keys {sorted(unknown)}")
    missing = [key for key in _REQUIRED if key not in raw]
    if missing:
        raise ManifestError(f"{where} is missing {missing}")
    host, account, config = raw["host"], raw["account"], raw["config"]
    if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
        raise ManifestError(f"{where} host must be a host name (dev1 / dev2), got {host!r}")
    if not isinstance(account, str) or not _ACCOUNT_RE.fullmatch(account):
        raise ManifestError(f"{where} account must be a unix account name, got {account!r}")
    if not isinstance(config, str) or not config.startswith(("/", "~/")) or not config.isprintable():
        raise ManifestError(f"{where} config must be an absolute path or start with ~/, got {config!r}")
    machines = raw["machines"]
    if not isinstance(machines, list) or not all(isinstance(m, str) and is_valid_machine_name(m) for m in machines):
        raise ManifestError(f"{where} machines must be a list of machine names")
    if not machines:
        raise ManifestError(f"{where} lists no machines — remove the project from the manifest instead")
    if len(set(machines)) != len(machines):
        raise ManifestError(f"{where} lists a machine twice")
    mode = raw.get("mode", MODE_GATEWAY)
    if mode not in (MODE_GATEWAY, MODE_DIRECT):
        raise ManifestError(f"{where} mode must be {MODE_GATEWAY!r} or {MODE_DIRECT!r}, got {mode!r}")
    fleet_only = raw.get("fleet_only", False)
    if not isinstance(fleet_only, bool):
        raise ManifestError(f"{where} fleet_only must be true or false, got {fleet_only!r}")
    if fleet_only and mode != MODE_GATEWAY:
        raise ManifestError(f"{where} fleet_only needs mode = {MODE_GATEWAY!r}: a direct project has no fleet server")
    aliases = raw.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(a, str) and _PROJECT_RE.fullmatch(a) for a in aliases):
        raise ManifestError(f"{where} aliases must be a list of project names")
    project = Project(
        name=name,
        host=host,
        account=account,
        config=config,
        machines=tuple(machines),
        mode=mode,
        fleet_only=fleet_only,
        aliases=tuple(aliases),
    )
    try:
        validate_consumer_name(project.consumer)
    except RegistryError as exc:  # say which manifest entry produced the bad name
        raise ManifestError(f"{where}: {exc}") from exc
    return project


def remove_machines(path: Path, names: list[str], *, dry_run: bool = False) -> Manifest:
    """Take *names* out of every project's ``machines`` (#109); returns the manifest after.

    Refuses (``ManifestError``, nothing written) when a project would be left with no machines: the
    manifest forbids an empty list, and the owner decides whether that project goes or changes.
    Edits TEXT like ``add_machine`` (comments stay), written only when the result parses to exactly
    the expected manifest; a dry run only computes it."""
    gone = set(names)
    with _manifest_lock(path, dry_run):
        manifest = load_manifest(path)
        _refuse_rig_boxes(path, manifest, gone)
        emptied = sorted(n for n, p in manifest.projects.items() if p.machines and set(p.machines) <= gone)
        if emptied:
            raise ManifestError(
                f"{path}: project(s) {', '.join(emptied)} would be left with no machines — remove or edit"
                " those projects in projects.toml first; nothing changed"
            )
        text = path.read_bytes().decode("utf-8")
        expected = dict(manifest.projects)
        for name, project in manifest.projects.items():
            if gone & set(project.machines):
                text = _edit_machines(text, name, lambda value: None if value in gone else value)
                expected[name] = replace(project, machines=tuple(m for m in project.machines if m not in gone))
        return _commit_edit(path, text, manifest, expected, f"remove {', '.join(sorted(gone))}", dry_run)


def rename_machine(path: Path, old: str, new: str, *, dry_run: bool = False) -> Manifest:
    """Replace *old* by *new* in every project's ``machines`` (#109), in place (the order stays).
    Same text edit and parse-check as ``remove_machines``; returns the manifest after."""
    if not is_valid_machine_name(new):
        raise ManifestError(f"invalid machine name {new!r}: use letters, digits and . _ -")
    with _manifest_lock(path, dry_run):
        manifest = load_manifest(path)
        _refuse_rig_boxes(path, manifest, {old})
        clash = sorted(n for n, p in manifest.projects.items() if new in p.machines)
        if clash and not any(old in p.machines for p in manifest.projects.values()):
            return manifest  # already renamed (a rerun after a later step failed): nothing to do
        if clash:
            raise ManifestError(f"{path}: {new!r} is already in project(s) {', '.join(clash)}; nothing changed")
        text = path.read_bytes().decode("utf-8")
        expected = dict(manifest.projects)
        for name, project in manifest.projects.items():
            if old in project.machines:
                text = _edit_machines(text, name, lambda value: new if value == old else value)
                expected[name] = replace(project, machines=tuple(new if m == old else m for m in project.machines))
        return _commit_edit(path, text, manifest, expected, f"rename {old} to {new}", dry_run)


def _refuse_rig_boxes(path: Path, manifest: Manifest, names: set[str]) -> None:
    """A machine that ``[rig_lease.machines]`` names is not removed or renamed: the table would then
    name a machine that is gone, and the box would lose its protection without a word (#165)."""
    named = sorted(names & set(manifest.rig_lease.machines.values())) if manifest.rig_lease is not None else []
    if named:
        raise ManifestError(
            f"{path}: {', '.join(named)} is a rig box: change its line in [rig_lease.machines] by hand first;"
            " nothing changed"
        )


def _manifest_lock(path: Path, dry_run: bool):
    """The manifest lock; none for a dry run, which must not even create the lock file."""
    return contextlib.nullcontext() if dry_run else fileops.exclusive_lock(str(path.parent / ".projects.lock"))


def _commit_edit(
    path: Path, edited: str, manifest: Manifest, expected: dict[str, Project], what: str, dry_run: bool
) -> Manifest:
    """Write *edited* (backup, atomic, mode kept) only when it parses to exactly *expected*."""
    try:
        after = parse_manifest(tomllib.loads(edited), path)
    except (tomllib.TOMLDecodeError, ManifestError) as exc:
        raise ManifestError(f"{path}: could not {what}: {exc} — edit it by hand") from exc
    if after != replace(manifest, projects=expected):
        raise ManifestError(f"{path}: could not {what}: edit it by hand")
    if not dry_run and after != manifest:
        target = fileops.expand(str(path))
        mode = stat.S_IMODE(os.stat(target).st_mode)
        fileops.write_with_backup(target, edited.encode("utf-8"), _dt.date.today().isoformat())
        os.chmod(target, mode)
    return after


def add_machine(path: Path, project: str, machine: str) -> bool:
    """Add *machine* to *project*'s ``machines`` in the manifest file; False when it is listed.

    The file is the owner's, comments and layout included, so this edits the text, under a lock,
    through fileops (a backup, an atomic write, a symlink stays one). It is written only when the
    edited text parses to the same manifest plus that one machine."""
    with fileops.exclusive_lock(str(path.parent / ".projects.lock")):
        manifest = load_manifest(path)
        current = manifest.projects.get(project)
        if current is None:
            raise ManifestError(f"{path}: no project {project!r}")
        if machine in current.machines:
            return False
        edited = _insert_machine(path.read_bytes().decode("utf-8"), project, machine)
        expected = {**manifest.projects, project: replace(current, machines=(*current.machines, machine))}
        _commit_edit(path, edited, manifest, expected, f"add {machine!r} to {project!r}", dry_run=False)
    return True


def _machines_key(text: str, project: str) -> int:
    """The index just after the ``[`` of the project's ``machines = [`` (ManifestError if none)."""
    name = re.escape(project)
    header = re.search(rf"""^[ \t]*\[projects\.(?:{name}|"{name}"|'{name}')\][ \t]*(?:#.*)?\r?$""", text, re.MULTILINE)
    if header is None:
        raise ManifestError(f"no [projects.{project}] line found: edit the manifest by hand")
    following = re.compile(r"^[ \t]*\[", re.MULTILINE).search(text, header.end())
    end = following.start() if following else len(text)
    key = re.compile(r"^[ \t]*machines[ \t]*=[ \t]*\[", re.MULTILINE).search(text, header.end(), end)
    if key is None:
        raise ManifestError(f"no machines array found in [projects.{project}]: edit the manifest by hand")
    return key.end()


def _array_strings(text: str, start: int) -> list[tuple[int, int]]:
    """``(start, end)`` of every string value of the array opening at *start* (comments skipped)."""
    found, i = [], start
    while i < len(text) and text[i] != "]":
        char = text[i]
        if char == "#":
            i = text.index("\n", i) if "\n" in text[i:] else len(text)
        elif char in "\"'":
            end = text.index(char, i + 1) + 1
            found.append((i, end))
            i = end
        else:
            i += 1
    return found


def _edit_machines(text: str, project: str, change) -> str:
    """*text* with each machine name of the project's array replaced by ``change(name)``; None
    removes it with its comma (or its whole line when it stands alone on one). The caller
    parse-checks the result, so a layout this cannot handle is refused, never written wrong."""
    for begin, end in reversed(_array_strings(text, _machines_key(text, project))):
        value = text[begin + 1 : end - 1]
        replacement = change(value)
        if replacement == value:
            continue
        if replacement is not None:
            text = f'{text[:begin]}"{replacement}"{text[end:]}'
            continue
        line_start = text.rfind("\n", 0, begin) + 1
        rest = re.compile(r"[ \t]*,?[ \t]*(?:#[^\r\n]*)?\r?\n").match(text, end)
        if not text[line_start:begin].strip() and rest:  # alone on its line: the line goes
            text = text[:line_start] + text[rest.end():]
            continue
        after = re.compile(r"[ \t]*,[ \t]*").match(text, end)
        if after:  # "a", "b"  ->  drop  "a",_
            head, tail = text[:begin], text[after.end():]
            if tail[:1] in ("\n", "\r", "#", ""):  # the line ends here: no trailing blank left behind
                head = head.rstrip(" \t")
            text = head + tail
            continue
        before = re.compile(r",[ \t\r\n]*$").search(text, 0, begin)
        if before is None:
            raise ManifestError(f"[projects.{project}]: cannot remove {value!r} from its array: edit it by hand")
        text = text[:before.start()] + text[end:]
    return text


def _insert_machine(text: str, project: str, machine: str) -> str:
    """*text* with ``"machine"`` after the last value of the project's ``machines`` array."""
    last_value, trailing_comma, i = -1, False, _machines_key(text, project)
    while i < len(text) and text[i] != "]":
        char = text[i]
        if char == "#":
            i = text.index("\n", i) if "\n" in text[i:] else len(text)
        elif char in "\"'":
            i = text.index(char, i + 1) + 1
            last_value, trailing_comma = i, False
        else:
            trailing_comma = trailing_comma or char == ","
            i += 1
    if last_value < 0:
        raise ManifestError(f"[projects.{project}] has an empty machines array: edit the manifest by hand")
    if not trailing_comma:
        return f'{text[:last_value]}, "{machine}"{text[last_value:]}'
    comma = text.index(",", last_value)
    line_start = text.rfind("\n", 0, last_value) + 1
    indent = text[line_start : len(text[line_start:]) - len(text[line_start:].lstrip(" \t")) + line_start]
    return f'{text[:comma + 1]}\n{indent}"{machine}",{text[comma + 1:]}'
