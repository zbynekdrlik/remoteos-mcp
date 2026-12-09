"""The machine key store (#51): ONE place for every machine's url + bearer key.

``~/.config/remoteos-gateway/machines.json`` on dev1, 0600 in a 0700 directory, never in git::

    {
      "linux-cam1": {"url": "http://cam1.lan:8092/mcp", "key": "<key>", "org": "nlmedia"},
      "linux-cam2": {"url": "http://cam2.lan:8092/mcp", "key": "<key>", "org": "nlmedia",
                     "repair": {"ssh": "root@cam2.lan", "key_file": "/etc/remoteos-mcp/config.json"}}
    }

It is the gateway's machine source (``serve --machines``): a key changed here reaches every
consumer on its next call, with no consumer-side change. It is edited only through the CLI:

- ``machine set-key <name>`` — the key on stdin (never an argv), probed before it is stored;
- ``machine import``         — the one-time build from today's per-project MCP configs;
- ``machine repair-recipe``  — the explicit 401 auto-repair recipe ``check`` may use;
- ``machine set-org``        — the company a machine belongs to (#105): ``nlmedia`` / ``slovnormal``;
- ``machine set-sleep``      — a box switched off after hours (#118): ``check`` reports it only when
                               it has not been up today by 10:00 (``sleep_rule.py``); ``occasional``
                               (#130): a box off for any length of time, never in the owner notice;
- ``machine add-alias`` / ``remove-alias`` — a further name for fleet calls (#162).

Keys are never logged or printed: output shows ``mask_secret`` (length + a sha256 prefix).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from remoteos.gateway import fileops
from remoteos.gateway.probe import (
    STATE_OK,
    STATE_UNAUTHORIZED,
    STATE_UNREACHABLE,
    ProbeResult,
    probe_many,
    probe_one,
)
from remoteos.gateway.registry import (
    DEFAULT_MACHINES_PATH,
    SLEEP_MODES,
    SLEEP_OCCASIONAL,
    SLEEP_ON,
    MachineEntry,
    MachineSourceError,
    alias_owners,
    authorization_header,
    check_aliases,
    is_legacy_mcp_config,
    is_valid_machine_name,
    parse_keystore,
    read_json_file,
    validate_http_url,
    validate_key,
    validate_org,
    warn_if_loose_permissions,
)

logger = logging.getLogger("remoteos.gateway.keystore")

DEFAULT_KEYSTORE_PATH = DEFAULT_MACHINES_PATH
# Fleet machines are named win-* / linux-* / mac-*. Other MCP servers in a project config
# (n8n, codex-bridge behind Cloudflare Access, ...) must never land in the key store.
DEFAULT_IMPORT_MATCH = r"(win|linux|mac)-[A-Za-z0-9._-]+"


class KeystoreError(MachineSourceError):
    """The key store is unreadable/invalid, or a requested key-store edit is refused."""


def mask_secret(value: str) -> str:
    """What output may show of a key or token: its length and a 12-hex sha256 prefix."""
    return f"<{len(value)} chars, sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]}...>"


def bearer_value(header: str) -> str | None:
    """The credential of an ``Authorization: Bearer <x>`` header value, else None."""
    scheme, _, rest = header.strip().partition(" ")
    rest = rest.strip()
    return rest if scheme.lower() == "bearer" and rest else None


# -- file I/O ---------------------------------------------------------------------------


def load_keystore(path: Path, *, missing_ok: bool = False) -> dict[str, MachineEntry]:
    """Load and strictly validate the key store. A missing file is empty only with *missing_ok*."""
    if missing_ok and not path.exists():
        return {}
    data = read_json_file(path, "key store")
    if is_legacy_mcp_config(data):
        raise KeystoreError(
            f"{path} is an MCP config (mcpServers), not the key store. Build the key store with "
            "`remoteos-gateway machine import` and point --machines at it."
        )
    entries = parse_keystore(data, f"key store {path}")
    warn_if_loose_permissions(path, "key store")
    return entries


def _payload(entries: dict[str, MachineEntry]) -> str:
    return json.dumps({name: entries[name].to_json() for name in sorted(entries)}, indent=2) + "\n"


def save_keystore(path: Path, entries: dict[str, MachineEntry]) -> None:
    """Atomically write the key store, 0600 (its directory 0700 when created)."""
    fileops.atomic_write(str(path), _payload(entries).encode("utf-8"))
    logger.info("key store %s written: %d machine(s)", path, len(entries))


@contextlib.contextmanager
def edit_keystore(path: Path) -> Iterator[dict[str, MachineEntry]]:
    """Lock, load (missing = empty), yield the dict for editing, then save it — only when it
    changed: every write makes the running gateway reload, and a no-op must not."""
    with fileops.exclusive_lock(str(path.with_name(path.name + ".lock"))):
        entries = load_keystore(path, missing_ok=True)
        before = _payload(entries)  # a missing store loads as {}: a no-op never creates an EMPTY one
        yield entries
        if _payload(entries) != before:
            check_aliases(entries, f"nothing changed in {path}")  # the last guard, for every command
            save_keystore(path, entries)


def refuse_alias(entries: dict[str, MachineEntry], name: str) -> None:
    """A machine cannot take a name that is an alias (#162): refused before anything is done."""
    owner = alias_owners(entries).get(name)
    if owner is not None:
        raise KeystoreError(
            f"{name!r} is an alias of machine {owner!r} — nothing changed; use {owner!r}, or free the name with"
            f" `remoteos-gateway machine remove-alias {owner} {name}`"
        )


# -- set-key ------------------------------------------------------------------------------


@dataclass(frozen=True)
class SetKeyOutcome:
    name: str
    created: bool
    url: str
    probe: ProbeResult


def set_key(
    path: Path,
    name: str,
    key: str,
    *,
    url: str | None = None,
    org: str | None = None,
    force: bool = False,
    probe: Callable[[str, str | None], ProbeResult] = probe_one,
) -> SetKeyOutcome:
    """Store *key* for machine *name* after probing it. A key the machine REJECTS (401) is
    refused unless *force*: a typo must not cut every project off that machine. An unreachable
    machine is stored anyway (a rotation may be staged before the box is up). A NEW machine needs
    its *org* (#105); a known one keeps its org (*org* may only set a missing one: a change of
    company is ``set_org``, whose CLI names the projects it would mix)."""
    if not is_valid_machine_name(name):
        raise KeystoreError(f"invalid machine name {name!r}: use letters, digits and . _ -")
    validate_key(key)
    if org is not None:
        validate_org(org, what="--org")
    known = load_keystore(path, missing_ok=True)
    refuse_alias(known, name)
    current = known.get(name)
    if current is None and url is None:
        raise KeystoreError(f"machine {name!r} is not in the key store {path} — add it with --url <its /mcp url>")
    if current is None and org is None:
        raise KeystoreError(f"machine {name!r} is new: say which company it belongs to with --org nlmedia|slovnormal")
    if current is not None and None not in (org, current.org) and org != current.org:
        raise KeystoreError(
            f"machine {name!r} is {current.org}, not {org} — nothing changed; a company change is"
            " `remoteos-gateway machine set-org` (it says which projects it would mix)"
        )
    target = validate_http_url(url, what="--url") if url is not None else current.url
    result = probe(target, f"Bearer {key}")
    if result.state == STATE_UNAUTHORIZED and not force:
        raise KeystoreError(
            f"{name}: the machine REJECTS this key ({result.detail}) — nothing changed. "
            "Check the key, or store it anyway with --force."
        )
    with edit_keystore(path) as entries:
        existing = entries.get(name)
        if existing is None:
            entries[name] = MachineEntry(url=target, key=key, org=org)
        else:  # the repair recipe and the aliases stay; the org stays unless one was given
            entries[name] = replace(existing, url=target, key=key, org=org or existing.org)
    logger.info("key store: %s %s (probe %s)", name, "added" if current is None else "key set", result.state)
    return SetKeyOutcome(name=name, created=current is None, url=target, probe=result)


# -- set-org ------------------------------------------------------------------------------


def set_org(path: Path, org: str, names: Iterable[str]) -> list[str]:
    """Set the company of every machine in *names* to *org*, all or nothing: one name that is not
    in the key store refuses the whole call. Returns the machines whose org CHANGED. Only the org
    is touched: url, key and repair recipe are written back as they are (never read out)."""
    validate_org(org)
    wanted = list(dict.fromkeys(names))
    if not wanted:
        raise KeystoreError("name at least one machine")
    changed: list[str] = []
    with edit_keystore(path) as entries:
        unknown = [name for name in wanted if name not in entries]
        if unknown:
            raise KeystoreError(f"not in the key store {path}: {', '.join(unknown)} — nothing changed")
        for name in wanted:
            if entries[name].org != org:
                entries[name] = replace(entries[name], org=org)
                changed.append(name)
    for name in changed:
        logger.info("key store: %s org set to %s", name, org)
    return changed


# -- set-sleep (#118) ----------------------------------------------------------------------


def set_sleep(path: Path, name: str, mode: str) -> bool:
    """Set machine *name*'s sleep mode, one of ``SLEEP_MODES`` (``off`` / ``on`` / ``occasional``).
    Returns whether it CHANGED (an unchanged mode writes nothing, so the gateway does not reload).
    Only ``may_sleep`` and ``occasional`` are touched."""
    if mode not in SLEEP_MODES:
        raise KeystoreError(f"sleep mode must be one of {', '.join(SLEEP_MODES)} — nothing changed")
    with edit_keystore(path) as entries:
        current = entries.get(name)
        if current is None:
            raise KeystoreError(f"not in the key store {path}: {name} — nothing changed")
        if current.sleep == mode:
            return False
        entries[name] = replace(
            current, may_sleep=mode in (SLEEP_ON, SLEEP_OCCASIONAL), occasional=mode == SLEEP_OCCASIONAL
        )
    logger.info("key store: %s sleep set to %s", name, mode)
    return True


# -- aliases (#162) ---------------------------------------------------------------------------


def _edit_aliases(path: Path, name: str, change: Callable[[dict[str, MachineEntry]], tuple[str, ...]]) -> bool:
    with edit_keystore(path) as entries:
        refuse_alias(entries, name)
        if name not in entries:
            raise KeystoreError(f"not in the key store {path}: {name} — nothing changed")
        aliases = change(entries)
        if aliases == entries[name].aliases:
            return False
        entries[name] = replace(entries[name], aliases=aliases)
    logger.info("key store: %s aliases set to %s", name, ", ".join(aliases) or "none")
    return True


def add_alias(path: Path, name: str, alias: str) -> bool:
    """Give machine *name* the further name *alias*; False when it has it already. Refused: an invalid
    name, a machine's name, another machine's alias. No access changes: allow-lists hold *name* only."""
    if not is_valid_machine_name(alias):
        raise KeystoreError(f"invalid alias {alias!r}: use letters, digits and . _ - (and not 'fleet')")

    def change(entries: dict[str, MachineEntry]) -> tuple[str, ...]:
        if alias in entries:
            raise KeystoreError(f"{alias!r} is a machine's name — nothing changed")
        if alias in entries[name].aliases:
            return entries[name].aliases
        refuse_alias(entries, alias)
        return (*entries[name].aliases, alias)

    return _edit_aliases(path, name, change)


def remove_alias(path: Path, name: str, alias: str) -> None:
    """Take *alias* away from machine *name*; refused when it is not one of its aliases."""

    def change(entries: dict[str, MachineEntry]) -> tuple[str, ...]:
        if alias not in entries[name].aliases:
            raise KeystoreError(f"{alias!r} is not an alias of {name!r} — nothing changed")
        return tuple(a for a in entries[name].aliases if a != alias)

    _edit_aliases(path, name, change)


# -- remove / rename (#109) ------------------------------------------------------------------


def remove_machines(path: Path, names: Iterable[str]) -> dict[str, MachineEntry]:
    """Take *names* out of the key store, all or nothing: one name that is not there refuses the
    whole call. Returns the removed entries (their urls retire their direct config entries)."""
    wanted = list(dict.fromkeys(names))
    if not wanted:
        raise KeystoreError("name at least one machine")
    with edit_keystore(path) as entries:
        unknown = [name for name in wanted if name not in entries]
        if unknown:
            raise KeystoreError(f"not in the key store {path}: {', '.join(unknown)} — nothing changed")
        removed = {name: entries.pop(name) for name in wanted}
    for name, entry in removed.items():
        logger.info("key store: %s removed (url %s, org %s)", name, entry.url, entry.org)
    return removed


def rename_machine(path: Path, old: str, new: str) -> MachineEntry:
    """Move *old*'s entry to *new* as it is (url, key, org, repair recipe, aliases). *new* must be
    a valid name that is not in the key store, not as an alias either. Returns the moved entry."""
    if not is_valid_machine_name(new):
        raise KeystoreError(f"invalid machine name {new!r}: use letters, digits and . _ -")
    with edit_keystore(path) as entries:
        if old not in entries:
            raise KeystoreError(f"machine {old!r} is not in the key store {path} — nothing changed")
        if new in entries:
            raise KeystoreError(f"machine {new!r} is already in the key store {path} — nothing changed")
        refuse_alias(entries, new)
        entries[new] = entry = entries.pop(old)
    logger.info("key store: %s renamed to %s (url %s, org %s)", old, new, entry.url, entry.org)
    return entry


def missing_orgs(entries: dict[str, MachineEntry], names: Iterable[str] | None = None) -> list[str]:
    """The machines (of *names*, else all) that have no org yet, sorted."""
    pool = entries if names is None else [n for n in names if n in entries]
    return sorted(n for n in pool if entries[n].org is None)


# -- import from the per-project MCP configs ----------------------------------------------


@dataclass(frozen=True)
class KeyCopy:
    url: str
    key: str = field(repr=False)


@dataclass
class ImportDecision:
    """How one machine's key was chosen. ``verdict``: ``verified`` (a copy answered 200) or
    the reason none did (``unreachable`` / ``401`` / ``error``) — then the key store's own entry,
    else the most common copy, is kept."""

    name: str
    chosen: KeyCopy
    chosen_sources: list[str]
    verdict: str
    detail: str
    copies: int
    distinct: int
    stale_sources: list[str]
    kept_store: bool = False  # nothing verified, so the key store's own entry was kept
    other_url_sources: list[str] = field(default_factory=list)  # copies at ANOTHER url, ignored

    @property
    def flagged(self) -> bool:
        return self.verdict != "verified"


@dataclass
class ImportScan:
    copies: dict[str, dict[KeyCopy, list[str]]] = field(default_factory=dict)  # name -> copy -> sources
    notes: list[str] = field(default_factory=list)  # skipped sources / entries (never a key)


def scan_sources(
    sources: Iterable[tuple[str, str]], *, match: str = DEFAULT_IMPORT_MATCH, skip_url_prefix: str | None = None
) -> ImportScan:
    """Collect every machine-key copy from MCP-config texts ``(label, text)``.

    A copy is an ``mcpServers`` entry whose NAME fully matches *match*, with an http(s) url
    and an ``Authorization: Bearer <key>`` header. Entries pointing at the gateway itself
    (*skip_url_prefix*) carry a project token, not a machine key, and are skipped.
    """
    pattern = re.compile(match)
    scan = ImportScan()
    for label, text in sources:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as exc:
            scan.notes.append(f"{label}: not valid JSON ({exc}) — skipped")
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            scan.notes.append(f"{label}: no mcpServers object — skipped")
            continue
        for name, entry in servers.items():
            if not isinstance(name, str) or not pattern.fullmatch(name) or not is_valid_machine_name(name):
                continue
            url = entry.get("url") if isinstance(entry, dict) else None
            if not isinstance(url, str):
                scan.notes.append(f"{label}: {name} has no url — skipped")
                continue
            if skip_url_prefix and url.startswith(skip_url_prefix.rstrip("/") + "/"):
                continue  # a generated gateway entry: a project token, not a machine key
            try:
                validate_http_url(url)
            except MachineSourceError:
                scan.notes.append(f"{label}: {name} url is not http(s) — skipped")
                continue
            key = bearer_value(authorization_header(entry) or "")
            try:
                validate_key(key or "")
            except MachineSourceError:
                scan.notes.append(f"{label}: {name} has no usable 'Authorization: Bearer <key>' — skipped")
                continue
            scan.copies.setdefault(name, {}).setdefault(KeyCopy(url=url, key=key), []).append(label)
    return scan


def skip_aliases(scan: ImportScan, existing: dict[str, MachineEntry]) -> None:
    """Drop every copy whose name is an alias in the key store (#162), with a note: importing it would
    add a second machine under that name. Never probed."""
    for alias, owner in sorted(alias_owners(existing).items()):
        if scan.copies.pop(alias, None) is not None:
            scan.notes.append(f"{alias} is an alias of {owner} in the key store — skipped")


def resolve_import(
    scan: ImportScan,
    existing: dict[str, MachineEntry],
    *,
    prober: Callable[[list[tuple[object, str, str | None]]], dict[object, ProbeResult]] | None = None,
    accept_url_change: bool = False,
) -> list[ImportDecision]:
    """Pick one copy per machine: the copy that answers ``initialize`` with 200 wins (several:
    the most common of them). When none does, the key store's current entry is kept, else the
    most common copy — FLAGGED. The key store's own entry counts as one more copy (``key store``).

    For a machine the key store already has, only copies at ITS url count: a 200 from another
    url proves the key fits that url, not that it is this machine (a stale IP now used by
    another box). Those copies are listed, never probed (the key is not sent there) and never
    chosen, unless *accept_url_change*."""
    candidates: dict[str, dict[KeyCopy, list[str]]] = {}
    other_url: dict[str, list[str]] = {}
    for name, copies in scan.copies.items():
        merged: dict[KeyCopy, list[str]] = {}
        if name in existing:
            merged[KeyCopy(url=existing[name].url, key=existing[name].key)] = ["key store"]
        for copy, labels in copies.items():
            if name in existing and not accept_url_change and copy.url != existing[name].url:
                other_url.setdefault(name, []).extend(labels)
                continue
            merged.setdefault(copy, []).extend(labels)
        candidates[name] = merged

    targets = [((name, copy), copy.url, f"Bearer {copy.key}") for name, copies in candidates.items() for copy in copies]
    if prober is None:
        import asyncio

        results = asyncio.run(probe_many(targets))
    else:
        results = prober(targets)

    decisions: list[ImportDecision] = []
    for name in sorted(candidates):
        copies = candidates[name]
        order = list(copies)  # first appearance breaks ties
        ranked = sorted(order, key=lambda c: (-len(copies[c]), order.index(c)))
        ok = [c for c in ranked if results[(name, c)].state == STATE_OK]
        store_copy = KeyCopy(url=existing[name].url, key=existing[name].key) if name in existing else None
        kept_store = False
        if ok:
            chosen, verdict, detail = ok[0], "verified", results[(name, ok[0])].detail
        else:
            # Nothing verifies: an entry already in the key store (maybe a set-key made while the
            # box was down) is never replaced by an unverified copy; else the most common copy.
            kept_store = store_copy is not None
            chosen = store_copy if store_copy is not None else ranked[0]
            states = {results[(name, c)].state for c in ranked}
            if STATE_UNREACHABLE in states:
                verdict = STATE_UNREACHABLE
            elif states == {STATE_UNAUTHORIZED}:
                verdict = STATE_UNAUTHORIZED
            else:
                verdict = "error"
            detail = results[(name, chosen)].detail
        stale = sorted({label for c in order if c != chosen for label in copies[c]})
        decisions.append(
            ImportDecision(
                name=name,
                chosen=chosen,
                chosen_sources=list(copies[chosen]),
                verdict=verdict,
                detail=detail,
                copies=sum(len(v) for v in copies.values()),
                distinct=len(copies),
                stale_sources=stale,
                kept_store=kept_store,
                other_url_sources=sorted(set(other_url.get(name, []))),
            )
        )
    return decisions


def apply_import(
    path: Path, decisions: list[ImportDecision], *, snapshot: dict[str, MachineEntry] | None = None
) -> list[str]:
    """Write the decisions into the key store (keeping each machine's repair recipe).

    *snapshot* is the key store the decisions were made from. Under the lock, a machine whose
    entry changed since (a set-key or a repair while the import probed) is left as it is now,
    and a decision that only repeats the snapshot is a no-op. Returns the machines left alone
    because they changed meanwhile."""
    changed_meanwhile: list[str] = []
    with edit_keystore(path) as entries:
        for decision in decisions:
            existing = entries.get(decision.name)
            if snapshot is not None:
                before = snapshot.get(decision.name)
                if _pair(existing) != _pair(before):
                    changed_meanwhile.append(decision.name)
                    continue
                if _pair(before) == (decision.chosen.url, decision.chosen.key):
                    continue
            if existing is not None:  # its repair recipe, org and aliases stay
                entries[decision.name] = replace(existing, url=decision.chosen.url, key=decision.chosen.key)
            else:  # no org yet: sync-configs refuses until `machine set-org` set it (#105)
                entries[decision.name] = MachineEntry(url=decision.chosen.url, key=decision.chosen.key)
    return changed_meanwhile


def _pair(entry: MachineEntry | None) -> tuple[str, str] | None:
    return (entry.url, entry.key) if entry is not None else None


def describe_decision(decision: ImportDecision) -> str:
    """One report line — sources and states only, never a key."""
    copies = f"{decision.copies} cop{'y' if decision.copies == 1 else 'ies'}"
    if decision.distinct > 1:
        copies += f", {decision.distinct} DIFFERENT (conflict)"
    if decision.flagged:
        kept = "the key store's current copy" if decision.kept_store else "the most common copy"
        head = f"NOT VERIFIED ({decision.verdict}: {decision.detail}) — kept {kept}"
    else:
        head = f"verified ({decision.detail})"
    line = f"  {decision.name}: {copies} — {head}, from {', '.join(decision.chosen_sources)}; url {decision.chosen.url}"
    if decision.stale_sources:
        line += f"\n      a DIFFERENT copy is in: {', '.join(decision.stale_sources)}"
    if decision.other_url_sources:
        line += (
            f"\n      a copy at ANOTHER url is in: {', '.join(decision.other_url_sources)} — ignored (not probed);"
            " re-run with --accept-url-change if the machine really moved"
        )
    return line
