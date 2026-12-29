"""``remoteos-gateway sync-configs`` (#51): generate every project's MCP config from the manifest.

For each ``[projects.<name>]`` of ``projects.toml``:

- **gateway mode** (default): a consumer ``<name>@<host>`` exists in the registry with ONE
  stable token (minted once, kept in the generated file) and an allow-list EXACTLY equal to
  the manifest's machines. Each manifest machine's entry becomes
  ``{"type": "http", "url": "<gateway>/<machine>/mcp", "headers": {"Authorization": "Bearer <token>"}}``
  under the SAME server name, so every tool name (``mcp__<machine>__Shell``) stays. One more
  entry, ``fleet`` (``<gateway>/fleet/mcp``, same token), reaches a machine added later without
  a session restart. A ``fleet`` entry with another url is kept, with a warning.
- **fleet only** (``fleet_only = true``, gateway mode, #153): the ``fleet`` entry alone. The
  per-machine entries sync wrote go; the allow-list stays the manifest's machines. A foreign
  ``fleet`` entry then fails the project (it would be left with no MCP access).
- **direct mode** (remoteos-mcp; only the gateway's own account on its own host): the entries
  carry the key store's url + key, so the project can debug a machine when the gateway is down.
  The rig boxes (``[rig_lease.machines]``, #165) are the exception: the gateway enforces the lease
  there, so their entries are gateway entries, with a consumer whose allow-list is exactly those boxes.
  Take the table out and sync again to get direct entries for them (the gateway is down).

Only fleet entries change. An entry is the sync's own when its url is one sync writes (a
gateway url, or — in direct mode — the key store's url, or the url ``sync-direct.json`` records
for that name: ``direct_record``, #109) or it has sync's shape
(``.../<name>/mcp``) at another url with this project's registered token (an entry left at the
gateway's OLD url): such an entry whose machine left the manifest is removed. Every other entry
keeps its ORIGINAL member text (key as written, the colon's spacing, value) byte for byte, and
so does everything outside ``mcpServers``; only the
whitespace BETWEEN entries is rendered on a rewrite (a file with no ``mcpServers`` at all is
re-serialised as JSON). A config whose entries do not change is not written at all.
Writes are atomic, 0600, after a backup into ``.backup-<date>/`` (``fileops``). The live Claude
sessions of the written configs that need a restart are then printed and logged
(``live_sessions``; never sent to the owner, #109).

A managed consumer whose project left the manifest keeps its token hash with an EMPTY
allow-list (``--prune`` removes it), so undoing a mistaken manifest edit needs no new token.

Fail closed: an invalid or empty manifest, an invalid key store, a manifest machine missing
from the key store, a manifest machine with no org, a project whose machines belong to two orgs
(#105; only ``CROSS_ORG_PROJECTS`` may, and a ``CROSS_ORG_GRANTS`` machine is not counted),
or direct mode off the gateway's own account refuses the
whole run before anything changes; an unreadable / unparseable config, a config inside a git work tree (refused
at read, before any token is minted) or a missing ssh / sudo access fails that project only (its
allow-list is only ever narrowed). A file never carries a token the gateway
does not know — except the config of a project removed with ``--prune``, whose consumer is gone
on purpose. No key or token is ever printed or logged.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from remoteos.gateway.client_transport import link_id_of
from remoteos.gateway.direct_record import Record, load_record, record_path, save_record
from remoteos.gateway.keystore import bearer_value, mask_secret, missing_orgs
from remoteos.gateway.live_sessions import report_restarts
from remoteos.gateway.manifest import MODE_DIRECT, MODE_GATEWAY, Manifest, Project
from remoteos.gateway.measure_registry import machine_host
from remoteos.gateway.registry import (
    FLEET_SERVER,
    ORG_MISSING_HINT,
    SYNC_MANAGER,
    Consumer,
    MachineEntry,
    Registry,
    RegistryTransaction,
    authorization_header,
    registry_transaction,
    token_sha256,
)
from remoteos.gateway.targets import Target, TargetError, current_account, target_for

logger = logging.getLogger("remoteos.gateway.sync")

# The only projects whose machines may belong to more than one org (#105): the fleet-ops project
# that upgrades and debugs every box. A code constant on purpose: a manifest flag would let any
# project declare itself an exception.
CROSS_ORG_PROJECTS = frozenset({"remoteos-mcp"})

# Single machines one project may hold although they belong to the other org (#136): the owner's
# named exceptions, one (project, machine) pair each — never a whole project. mikrotik-pz is a
# Slovnormal project (predaj2/3) that also reaches Marek's nlmedia notebook (owner 28.11.2026).
CROSS_ORG_GRANTS = frozenset({("mikrotik-pz", "win-marek-nb")})


def org_checked(project: str, machines) -> list[str]:
    """The machines of *project* the one-org rule (#105) checks: all but its ``CROSS_ORG_GRANTS``."""
    return [m for m in machines if (project, m) not in CROSS_ORG_GRANTS]


class SyncError(Exception):
    """A project (or the whole run) is refused. The message never holds a secret."""


class ConfigFormatError(SyncError):
    """A project config is not JSON we can edit safely; it is never overwritten."""


def mint_token() -> str:
    return secrets.token_urlsafe(32)


# -- the mcpServers block, with each entry's ORIGINAL source text ---------------------------

_WS = re.compile(r"[ \t\n\r]*")
_DECODER = json.JSONDecoder()


@dataclass
class ServerEntry:
    name: str
    value: object = field(repr=False)  # holds tokens / keys
    raw: str = field(repr=False)  # the value's exact source text
    member: str = field(default="", repr=False)  # the whole member's text: key, colon, value


@dataclass
class ParsedConfig:
    """A config split around its ``mcpServers`` object. ``text is None``: no file yet."""

    text: str | None = field(repr=False)
    entries: list[ServerEntry] = field(default_factory=list)
    has_block: bool = False
    start: int = 0  # index just after mcpServers' "{"
    end: int = 0  # index of mcpServers' "}"
    lead: str = ""  # whitespace between "{" and the first entry
    trail: str = ""  # whitespace between the last entry and "}"
    line_indent: str = ""  # indentation of the line holding "mcpServers"


def _ws(text: str, i: int) -> int:
    return _WS.match(text, i).end()


def _scan_object(text: str, i: int) -> tuple[list[tuple[str, int, int, int, object]], int, str, str]:
    """Members ``(key, key_start, value_start, value_end, value)`` of the JSON object whose "{"
    is at *i*, plus the index of its "}" and the whitespace after "{" / before "}"."""
    members: list[tuple[str, int, int, int, object]] = []
    j = _ws(text, i + 1)
    lead = text[i + 1 : j]
    if text[j] == "}":
        return members, j, lead, ""
    while True:
        if text[j] != '"':
            raise ConfigFormatError("unexpected JSON layout")
        key_start = j
        key, j = _DECODER.raw_decode(text, j)
        j = _ws(text, j)
        if text[j] != ":":
            raise ConfigFormatError("unexpected JSON layout")
        value_start = _ws(text, j + 1)
        value, value_end = _DECODER.raw_decode(text, value_start)
        members.append((key, key_start, value_start, value_end, value))
        j = _ws(text, value_end)
        if text[j] == ",":
            j = _ws(text, j + 1)
            continue
        if text[j] == "}":
            return members, j, lead, text[value_end:j]
        raise ConfigFormatError("unexpected JSON layout")


def parse_config(text: str | None) -> ParsedConfig:
    if text is None:
        return ParsedConfig(text=None)
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ConfigFormatError(f"not valid JSON ({exc.__class__.__name__}) — left untouched") from exc
    try:  # a lone surrogate escape (\ud800) anywhere breaks hashing, output and the write-back
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigFormatError("holds a lone surrogate escape such as \\ud800 — left untouched") from exc
    if not isinstance(data, dict):
        raise ConfigFormatError("not a JSON object — left untouched")
    if "mcpServers" not in data:
        return ParsedConfig(text=text)
    if not isinstance(data["mcpServers"], dict):
        raise ConfigFormatError("'mcpServers' is not an object — left untouched")
    top, _, _, _ = _scan_object(text, _ws(text, 0))
    blocks = [m for m in top if m[0] == "mcpServers"]
    if len(blocks) != 1:
        raise ConfigFormatError("'mcpServers' appears more than once — left untouched")
    _, _, value_start, _, _ = blocks[0]
    members, close, lead, trail = _scan_object(text, value_start)
    names = [m[0] for m in members]
    if len(set(names)) != len(names):
        raise ConfigFormatError("a server name appears twice in mcpServers — left untouched")
    line_start = text.rfind("\n", 0, value_start) + 1
    line_indent = text[line_start : _ws(text, line_start)].replace("\n", "").replace("\r", "")
    return ParsedConfig(
        text=text,
        entries=[ServerEntry(name=k, value=v, raw=text[s:e], member=text[ks:e]) for k, ks, s, e, v in members],
        has_block=True,
        start=value_start + 1,
        end=close,
        lead=lead,
        trail=trail,
        line_indent=line_indent,
    )


def render_entry(value: dict, indent: str) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False).replace("\n", "\n" + indent)


def render_config(parsed: ParsedConfig, entries: list[tuple[str, str]]) -> str:
    """The config with mcpServers = *entries* ``(name, raw value text)``. Everything outside
    mcpServers is kept byte for byte, and so is every KEPT entry's whole member text (its key as
    written, the colon's spacing, its value): only the whitespace between entries is rendered."""
    if not parsed.has_block:
        data = json.loads(parsed.text) if parsed.text is not None else {}
        data["mcpServers"] = {name: json.loads(raw) for name, raw in entries}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    assert parsed.text is not None
    if not entries:
        return parsed.text[: parsed.start] + parsed.text[parsed.end :]
    indent = entry_indent(parsed)
    # an EMPTY block's inner whitespace is the closing brace's indent, not an entry's: never reuse it
    lead = parsed.lead if (parsed.entries and "\n" in parsed.lead) else "\n" + indent
    trail = parsed.trail if (parsed.entries and "\n" in parsed.trail) else "\n" + parsed.line_indent
    kept = {entry.name: entry for entry in parsed.entries}

    def member(name: str, raw: str) -> str:
        original = kept.get(name)
        if original is not None and original.raw == raw and original.member:
            return original.member  # e.g. "n8n-mcp" :  {...} stays exactly as written
        return f"{json.dumps(name, ensure_ascii=False)}: {raw}"

    body = ("," + lead).join(member(name, raw) for name, raw in entries)
    return parsed.text[: parsed.start] + lead + body + trail + parsed.text[parsed.end :]


def entry_indent(parsed: ParsedConfig) -> str:
    if parsed.entries and "\n" in parsed.lead:
        return parsed.lead.rsplit("\n", 1)[1]
    return parsed.line_indent + "  "


# -- the plan for one project -----------------------------------------------------------------


def gateway_entry(url: str, token: str) -> dict:
    return {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {token}"}}


def direct_entry(entry: MachineEntry) -> dict:
    return {"type": "http", "url": entry.url, "headers": {"Authorization": entry.authorization}}


def _url(value: object) -> object:
    return value.get("url") if isinstance(value, dict) else None


@dataclass
class ProjectPlan:
    project: Project
    target: Target
    old_text: str | None = field(repr=False)  # holds tokens / keys
    new_text: str = field(repr=False)
    routed: tuple[str, ...] = ()  # the machines it reaches through the gateway: its allow-list
    token: str | None = field(default=None, repr=False)  # None: it reaches no machine that way
    new_token: bool = False
    held_hashes: frozenset[str] = frozenset()  # sha256 of every bearer token the file holds NOW
    lines: list[str] = field(default_factory=list)  # what changes in the file (masked)
    notes: list[str] = field(default_factory=list)  # warnings (masked)
    direct_urls: dict[str, str] = field(default_factory=dict)  # direct mode: what the file holds after
    seed: dict[str, str] = field(default_factory=dict)  # direct mode, no record yet: entries already sync's

    @property
    def file_changes(self) -> bool:
        return self.old_text != self.new_text


def plan_project(
    project: Project,
    target: Target,
    old_text: str | None,
    *,
    manifest: Manifest,
    keystore: dict[str, MachineEntry],
    registry: Registry,
    mint: Callable[[], str] = mint_token,
    recorded: dict[str, str] | None = None,
) -> ProjectPlan:
    """*recorded*: what ``sync-direct.json`` says sync wrote into this (direct) config (``machine
    remove`` / ``rename`` add the urls they retire before their first change), None when there is
    no record for it yet."""
    parsed = parse_config(old_text)
    plan = ProjectPlan(
        project=project, target=target, old_text=old_text, new_text="", routed=manifest.routed(project)
    )
    consumer = registry.consumers.get(project.consumer) if plan.routed else None
    own_hashes = set(consumer.sha256) if consumer is not None and consumer.managed_by == SYNC_MANAGER else set()

    def owned(name: str, value: object) -> bool:
        """Did sync write this entry? A gateway url; a key-store url in direct mode; or sync's
        gateway SHAPE (``.../<name>/mcp``) at another gateway url carrying this project's
        registered token — an entry left at the gateway's OLD url after a url change. A
        hand-made alias (another name) keeps its place even with the token copied into it."""
        url = _url(value)
        if url == manifest.machine_url(name):
            return True
        if project.mode == MODE_DIRECT and name in keystore and url == keystore[name].url:
            return True
        if project.mode == MODE_DIRECT and isinstance(url, str) and (recorded or {}).get(name) == url:
            return True  # recorded: sync wrote it; its machine left the key store or moved (#109)
        if not (isinstance(url, str) and url.endswith(f"/{name}/mcp")):
            return False
        token = bearer_value(authorization_header(value) or "")
        return token is not None and token_sha256(token) in own_hashes

    if plan.routed:
        if consumer is not None and consumer.managed_by != SYNC_MANAGER:
            raise SyncError(
                f"consumer {project.consumer} already exists and is not managed by sync-configs — refusing to "
                f"take it over (revoke it with `remoteos-gateway consumer revoke {project.consumer}`, or rename)"
            )
        plan.token = _reusable_token(parsed, manifest, consumer)
        if plan.token is None:
            plan.token, plan.new_token = mint(), True
        plan.held_hashes = frozenset(
            token_sha256(token)
            for entry in parsed.entries
            if (token := bearer_value(authorization_header(entry.value) or "")) is not None
        )
    if project.mode == MODE_GATEWAY:
        # fleet_only (#153): the fleet server alone; the allow-list is still ``machines``.
        machine_entries = () if project.fleet_only else project.machines
        desired = {m: gateway_entry(manifest.machine_url(m), plan.token) for m in machine_entries}
        # Sync's shape is enough here, unlike owned(): at an old gateway url its token may be long
        # unregistered, and a stuck entry would leave the project without a fleet server for good.
        fleet_url = next((_url(e.value) for e in parsed.entries if e.name == FLEET_SERVER), None)
        if fleet_url is None or (isinstance(fleet_url, str) and fleet_url.endswith(f"/{FLEET_SERVER}/mcp")):
            desired[FLEET_SERVER] = gateway_entry(manifest.machine_url(FLEET_SERVER), plan.token)
        elif project.fleet_only:
            raise SyncError(
                f"'{FLEET_SERVER}' in this config is not sync's, and fleet_only would leave this project no"
                " MCP access at all — rename that entry, or drop fleet_only"
            )
        else:
            plan.notes.append(
                f"  ! '{FLEET_SERVER}' in this config is not sync's — left as it is, so this project gets no"
                " fleet server (rename that entry to get it)"
            )
    else:
        desired = {
            m: gateway_entry(manifest.machine_url(m), plan.token) if m in plan.routed else direct_entry(keystore[m])
            for m in project.machines
        }
        plan.direct_urls = {m: keystore[m].url for m in project.machines if m not in plan.routed}
        if recorded is None:  # first run: today's entries at the key store's urls become owned
            plan.seed = {
                e.name: url
                for e in parsed.entries
                if e.name in keystore and (url := _url(e.value)) == keystore[e.name].url
            }

    indent = entry_indent(parsed)
    out: list[tuple[str, str]] = []
    kept: list[str] = []
    for entry in parsed.entries:
        if entry.name in desired:
            if entry.value == desired[entry.name]:
                out.append((entry.name, entry.raw))
            else:
                out.append((entry.name, render_entry(desired[entry.name], indent)))
                was = _url(entry.value)
                plan.lines.append(f"  ~ {_describe(entry.name, desired[entry.name], plan)}  (was {was})")
        elif owned(entry.name, entry.value):
            why = "fleet only" if project.fleet_only and entry.name in project.machines else "left the manifest"
            plan.lines.append(f"  - {entry.name}  ({why})")
        else:
            out.append((entry.name, entry.raw))
            kept.append(entry.name)
            if entry.name in keystore:
                plan.notes.append(
                    f"  ! {entry.name} is in the key store but not in the manifest — left as it is"
                    " (add it to the project's machines to route it through the gateway)"
                )
    present = {entry.name for entry in parsed.entries}
    for machine in desired:
        if machine not in present:
            out.append((machine, render_entry(desired[machine], indent)))
            plan.lines.append(f"  + {_describe(machine, desired[machine], plan)}")
    if kept:
        plan.lines.append(f"  = {len(kept)} other entr{'y' if len(kept) == 1 else 'ies'} unchanged: {', '.join(kept)}")
    for machine in plan.routed:
        if machine not in registry.exposed:
            plan.notes.append(
                f"  ! {machine} is not exposed — its requests get 404 until `remoteos-gateway expose {machine}`"
            )
    if parsed.has_block and out == [(entry.name, entry.raw) for entry in parsed.entries]:
        plan.new_text = old_text  # nothing changes: the file keeps its own layout, byte for byte
    else:
        plan.new_text = render_config(parsed, out)
    try:
        plan.new_text.encode("utf-8")  # refused HERE, before any token is registered for it
    except UnicodeEncodeError as exc:
        raise ConfigFormatError(
            "the config cannot be written back as UTF-8 (a lone surrogate escape such as \\ud800) — left untouched"
        ) from exc
    return plan


def _reusable_token(parsed: ParsedConfig, manifest: Manifest, consumer: Consumer | None) -> str | None:
    """The token already in this project's gateway entries, when it is registered for its consumer."""
    if consumer is None:
        return None
    for entry in parsed.entries:
        if _url(entry.value) != manifest.machine_url(entry.name):
            continue
        token = bearer_value(authorization_header(entry.value) or "")
        if token and token_sha256(token) in consumer.sha256:
            return token
    return None


def _describe(name: str, value: dict, plan: ProjectPlan) -> str:
    """An entry for output: url + the masked credential (never the credential)."""
    auth = value["headers"]["Authorization"]
    credential = auth[len("Bearer ") :]
    shown = "<new token>" if plan.new_token and credential == plan.token else mask_secret(credential)
    return f"{name}  -> {value['url']}  Authorization: Bearer {shown}"


# -- running ----------------------------------------------------------------------------------


@dataclass
class _Saver:
    """The ONE way the run saves the locked registry: only when it really changed (a no-op run
    writes nothing), and NEVER in a dry run — the single choke point, so no in-memory edit of a
    dry run (narrowing, withdrawing, --prune) can reach the file."""

    transaction: RegistryTransaction
    dry_run: bool = False
    saved: str = ""

    def __post_init__(self) -> None:
        self.saved = self._snapshot()

    def _snapshot(self) -> str:
        return json.dumps(self.transaction.registry.to_json(), sort_keys=True)

    def commit(self) -> bool:
        if self.dry_run:
            return False
        now = self._snapshot()
        if now == self.saved:
            return False
        self.transaction.save()
        self.saved = now
        return True


def validate_run(manifest: Manifest, keystore: dict[str, MachineEntry], *, local_host: str) -> None:
    """Whole-run checks, before anything is read or written."""
    if not manifest.projects:
        raise SyncError(
            "the manifest has no projects — refusing to run: an emptied or truncated projects.toml would withdraw"
            " every project's access. Nothing was changed."
        )
    missing = sorted(
        {f"{m} (project {p.name})" for p in manifest.projects.values() for m in p.machines if m not in keystore}
    )
    if missing:
        raise SyncError(
            "manifest machines missing from the key store: " + ", ".join(missing)
            + " — add them with `remoteos-gateway machine set-key <name> --url <url>`; nothing was changed"
        )
    _validate_rig_boxes(manifest, keystore)
    unset = missing_orgs(keystore, sorted({m for p in manifest.projects.values() for m in p.machines}))
    if unset:
        raise SyncError(
            f"manifest machines with no org in the key store: {', '.join(unset)} — {ORG_MISSING_HINT};"
            " nothing was changed"
        )
    mixed = [_org_mix(p, keystore) for p in manifest.projects.values() if p.name not in CROSS_ORG_PROJECTS]
    mixed = [line for line in mixed if line]
    if mixed:
        raise SyncError(
            "a project may hold machines of ONE org only (#105): " + "; ".join(mixed)
            + " — take the other org's machines out of projects.toml. Nothing was changed."
        )
    me = current_account()
    for project in manifest.projects.values():
        if project.mode == MODE_DIRECT and (project.host, project.account) != (local_host, me):
            raise SyncError(
                f"[projects.{project.name}]: mode = \"direct\" writes the machine keys themselves, so it is allowed"
                f" only for the gateway's own account ({me}@{local_host}); {project.name} is"
                f" {project.account}@{project.host}. Nothing was changed."
            )


def _validate_rig_boxes(manifest: Manifest, keystore: dict[str, MachineEntry]) -> None:
    """The lease (#165) protects a box by its machine name, so that name must exist and be the only one."""
    if manifest.rig_lease is None:
        return
    boxes = set(manifest.rig_lease.machines.values())
    if missing := sorted(boxes - set(keystore)):
        raise SyncError(
            f"[rig_lease.machines] names machines missing from the key store: {', '.join(missing)} — a box under a"
            " wrong name has no protection; nothing was changed"
        )
    names_at: dict[str, set[str]] = {}
    for name, entry in keystore.items():
        if (address := machine_host(entry.url)) is not None:
            names_at.setdefault(address, set()).add(name)
    double = sorted(" = ".join(sorted(names)) for names in names_at.values() if names & boxes and len(names) > 1)
    if double:
        raise SyncError(
            f"a rig box has two machines in the key store: {'; '.join(double)} — the rig lease protects only the name"
            " in [rig_lease.machines]: remove the other one (`remoteos-gateway machine remove`), or make it an alias."
            " Nothing was changed."
        )


def _org_mix(project: Project, keystore: dict[str, MachineEntry]) -> str:
    """``""`` when every machine of *project* has one org, else which machines have which."""
    by_org: dict[str, list[str]] = {}
    for machine in org_checked(project.name, project.machines):
        by_org.setdefault(keystore[machine].org or "?", []).append(machine)
    if len(by_org) < 2:
        return ""
    return f"[projects.{project.name}] mixes " + ", ".join(
        f"{org} ({', '.join(sorted(names))})" for org, names in sorted(by_org.items())
    )


def sync_configs(
    manifest: Manifest,
    keystore: dict[str, MachineEntry],
    registry_path,
    *,
    local_host: str,
    dry_run: bool,
    today: str,
    echo: Callable[[str], None],
    prune: bool = False,
    mint: Callable[[], str] = mint_token,
) -> int:
    """Run the sync; returns the number of FAILED projects (0 = everything is in place).

    *prune* removes managed consumers whose project left the manifest; without it they keep
    their token hash with an empty allow-list. The live sessions of the written configs are
    printed and logged (never notified, #109); a failed scan never counts as a failed project.
    """
    validate_run(manifest, keystore, local_host=local_host)
    client_machines = frozenset(name for name, entry in keystore.items() if link_id_of(entry.url))
    manifest = replace(manifest, client_machines=client_machines)
    failures = 0
    ledger_path = record_path(registry_path)
    new_record: Record = {}
    changed_projects: list[str] = []
    to_restart: list[tuple[Project, Target]] = []  # the configs written (a dry run: would be)
    try:
        with registry_transaction(registry_path) as transaction:
            saver = _Saver(transaction, dry_run=dry_run)
            record, record_usable = load_record(ledger_path)  # under the registry lock, like its write
            registry = transaction.registry
            for project in manifest.projects.values():
                target = target_for(project.host, project.account, local_host=local_host)
                head = f"{project.name} ({project.host}, {project.account}, {target.label}): {project.config}"
                try:
                    plan = plan_project(
                        project,
                        target,
                        target.read(project.config),
                        manifest=manifest,
                        keystore=keystore,
                        registry=registry,
                        mint=mint,
                        recorded=record.get(project.name) if record_usable else None,
                    )
                except (TargetError, SyncError) as exc:
                    failures += 1
                    if project.name in record:  # nothing known changed: keep what was recorded
                        new_record[project.name] = record[project.name]
                    echo(f"{head}\n  FAILED: {exc}")
                    _narrow_allow_list(registry, project, manifest.routed(project))
                    saver.commit()
                    logger.warning("sync-configs: project %s FAILED: %s", project.name, exc)
                    continue
                consumer_line = _consumer_change(registry, plan)
                if project.mode == MODE_DIRECT:  # confirmed below unless the write fails
                    new_record[project.name] = plan.direct_urls
                if not plan.file_changes and consumer_line is None:
                    echo(f"{project.name}: unchanged")
                    for note in plan.notes:
                        echo(note)
                    continue
                echo(head)
                for line in plan.lines + plan.notes:
                    echo(line)
                if consumer_line:
                    echo(consumer_line)
                if dry_run:
                    echo("  (dry run — nothing written)")
                    if plan.file_changes:
                        to_restart.append((project, target))
                    continue
                try:
                    written = _apply(plan, registry, saver, today)
                except TargetError as exc:
                    failures += 1
                    if project.mode == MODE_DIRECT:  # the file may hold either: both stay owned
                        before = record.get(project.name, plan.seed) if record_usable else plan.seed
                        new_record[project.name] = {**before, **plan.direct_urls}
                    echo(f"  FAILED: {exc}")
                    logger.warning("sync-configs: project %s write FAILED: %s", project.name, exc)
                    continue
                if written is not None:
                    changed_projects.append(project.name)
                    to_restart.append((project, target))
                    echo(f"  written (backup: {written.get('backup') or 'none — new file'})")
                logger.info("sync-configs: project %s in place (%s)", project.name, target.label)

            gateway_consumers = {p.consumer for p in manifest.projects.values() if manifest.routed(p)}
            present = {p.consumer: p.name for p in manifest.projects.values()}
            for name, consumer in sorted(registry.consumers.items()):
                if consumer.managed_by != SYNC_MANAGER or name in gateway_consumers:
                    continue
                if name in present:  # its entries are direct now, so the token left its file
                    why = f"{present[name]} reaches no machine through the gateway now"
                    undo = "the way back writes a new token and needs a restart"
                else:
                    why = "its project left the manifest"
                    undo = "its token stays registered, so putting the project back needs no restart"
                # Access goes (never broader than the manifest), the token hash stays: a mistaken
                # manifest edit, undone, restores the project with the SAME token and no restart.
                if prune:
                    echo(f"consumer {name}: {why} — "
                         + ("would be removed (dry run)" if dry_run else "removed (--prune)"))
                    del registry.consumers[name]
                    continue
                withdrawn = "access withdrawn" if consumer.machines else "access stays withdrawn"
                echo(f"consumer {name}: {why} — {withdrawn} (no machines; {undo})."
                     " `sync-configs --prune` removes the consumer.")
                consumer.machines = []
            saver.commit()  # a no-op in a dry run
            failures += _save_direct_record(ledger_path, record, record_usable, new_record, dry_run, echo)
    finally:  # a file already written needs its restart list even when the closing registry save failed
        report_restarts(to_restart, echo=echo, dry_run=dry_run)
    if dry_run:
        echo("dry run — nothing was written")
    elif changed_projects:
        echo(
            "Running Claude Code sessions of " + ", ".join(changed_projects) + " read their .mcp.json only at start:"
            " each needs ONE restart (or /mcp Reconnect). After that, a key change never reaches a session."
        )
    return failures


def _save_direct_record(
    path, record: Record, usable: bool, new_record: Record, dry_run: bool, echo: Callable[[str], None]
) -> int:
    """Write ``sync-direct.json`` when it changed (never in a dry run). 1 = it could not be written:
    the run fails, so the owner sees that the next removal may leave an entry behind."""
    if usable and new_record == record:
        return 0
    if dry_run:
        echo(f"{path.name}: would record {sum(len(e) for e in new_record.values())} direct entr(y/ies)"
             f" of {len(new_record)} project(s) (dry run)")
        return 0
    try:
        save_record(path, new_record)
    except OSError as exc:
        echo(f"{path.name}: FAILED to record the direct entries ({exc.__class__.__name__}: {exc})")
        logger.warning("sync-configs: direct record %s not written: %s", path, exc)
        return 1
    logger.info("sync-configs: direct record %s: %s", path, {p: sorted(e) for p, e in new_record.items()})
    return 0


def _consumer_change(registry: Registry, plan: ProjectPlan) -> str | None:
    """What the sync changes on the project's consumer, as one masked line (None: nothing)."""
    project = plan.project
    if plan.token is None:
        return None
    consumer = registry.consumers.get(project.consumer)
    digest = token_sha256(plan.token)
    machines = list(plan.routed)
    if consumer is not None and consumer.sha256 == [digest] and consumer.machines == machines:
        return None
    token = "<new token>" if plan.new_token else mask_secret(plan.token)
    state = "new" if consumer is None else "updated"
    return f"  consumer {project.consumer}: {state}, token {token}, machines: {', '.join(machines) or '(none)'}"


def _apply(plan: ProjectPlan, registry: Registry, saver: _Saver, today: str) -> dict | None:
    """Register the token, write the file, then drop stale token hashes — in that order, so no
    file ever carries a token the gateway does not know.

    A write that REPORTS failure may still have landed (ssh dropped after the remote finished,
    a lost reply, an fsync error after the rename), so nothing is rolled back: the consumer
    keeps the last CONFIRMED hash AND the new one, and the manifest's allow-list (never broader).
    The next run finds whichever token the file really holds, reuses it and prunes the other.
    """
    project = plan.project
    consumer = None
    if plan.token is not None:
        consumer = registry.consumers.get(project.consumer)
        if consumer is None:
            consumer = Consumer(added=today, managed_by=SYNC_MANAGER)
            registry.consumers[project.consumer] = consumer
        digest = token_sha256(plan.token)
        for name, other in registry.consumers.items():
            if other is not consumer and digest in other.sha256:  # pragma: no cover - a 256-bit collision
                raise TargetError(f"the token for {project.consumer} is already registered for {name}")
        consumer.managed_by = SYNC_MANAGER
        consumer.machines = list(plan.routed)
        if digest not in consumer.sha256:
            # Keep exactly ONE previous hash next to the new one — the one the file HOLDS right
            # now (its running sessions use it; the coming write may fail or may have landed), else
            # the first one, which the last confirmed write left. However many writes fail, the
            # file's token stays known and failed mints only rotate the second slot: never a pile.
            held = [h for h in consumer.sha256 if h in plan.held_hashes]
            consumer.sha256 = (held[:1] or consumer.sha256[:1]) + [digest]
        saver.commit()
    written = plan.target.write(project.config, plan.new_text, today) if plan.file_changes else None
    if consumer is not None:
        consumer.sha256 = [token_sha256(plan.token)]
        saver.commit()
    return written


def _narrow_allow_list(registry: Registry, project: Project, routed: tuple[str, ...]) -> None:
    """A failed project keeps its consumer, but never broader than the manifest."""
    consumer = registry.consumers.get(project.consumer)
    if consumer is not None and consumer.managed_by == SYNC_MANAGER:
        consumer.machines = [m for m in consumer.machines if m in routed]
