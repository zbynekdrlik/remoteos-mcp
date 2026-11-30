"""Read the measurement registry of dev1 (#151, requested by airuleset#1419): which boxes are declared,
and who holds one in an open measurement window.

airuleset owns the format, and each project account writes its own folder::

    /var/lib/airuleset/measure/<account>/boxes.json          {"boxes": {"<box>": {"addresses": [...]}}}
    /var/lib/airuleset/measure/<account>/windows/<box>.json  {"state": "open", "until": <epoch>, ...}

The folder name is the account and the file name is the box, whatever the fields say. A box's
addresses are merged across all accounts. A window is open while ``state == "open"`` and
``until > now``. The caller compares ``until`` when it asks, so a copy read earlier still ends a
window on time.

**Other accounts write these files, so they are untrusted input.**

- Each step below the root is opened relative to its parent folder with ``O_NOFOLLOW`` (no link is
  followed) and ``O_NONBLOCK`` (a FIFO or a leased file cannot make the open wait). A file must be a
  regular one and at most ``MAX_FILE_BYTES``.
- All limits are per account, and so is the number of accounts limited: no account can use up
  another's share, and together they limit the memory and the work. A file may have 1 MiB, as in
  airuleset, which limits nothing else. The other limits are far above real use (17 boxes on dev1).
- Every value is checked. A bad file, or a bad box in ``boxes.json``, is ignored on its own, and
  ``read_registry`` never raises for what it finds.
- Each problem is logged once (``ProblemLog``), under the account it belongs to. Its text never holds
  a value from a file: no address, no ``decision``.

Two differences from airuleset's reader are on purpose. It ignores a whole ``boxes.json`` for one
bad box or an extra key; we keep the good boxes, so a window on one of them is still seen. It also
checks ``owner``, which we never use, and refuses loopback, link-local and similar addresses. We
don't have to: an address here is never contacted, only compared with the key store's urls.

A machine belongs to a box when the host in its url is one of the box's declared addresses,
compared as text. There is no DNS lookup: it would add a network dependency, and a name can point
elsewhere later. A box that the gateway knows under another address must declare that address too.
"""

from __future__ import annotations

import ipaddress
import itertools
import json
import logging
import math
import os
import re
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Set
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_MEASURE_ROOT = Path("/var/lib/airuleset/measure")

MAX_FILE_BYTES = 1024 * 1024  # airuleset's own limit (its MAX_READ)
MAX_ACCOUNT_BYTES = 4 * MAX_FILE_BYTES  # read from one account's files in one round
MAX_BOXES = 500  # per account
MAX_ADDRESSES = 500  # per account, all its boxes together
MAX_ACCOUNTS = 64  # root makes their folders (24 on dev1)
MAX_WINDOWS = 500  # per account; a closed window's file stays, so about one per box
MAX_ENTRIES = 4 * MAX_WINDOWS  # names looked at in one folder, whatever they are
MAX_PROBLEMS = 20  # logged per account (ProblemLog)
PROBLEM_GONE_S = 3600.0  # a problem that comes back is logged again only after this long without it

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")  # airuleset's rule for an account and a box
_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9._-]{0,251}[a-z0-9])?")
_DIR_FLAGS = ("O_DIRECTORY", "O_NONBLOCK", "O_CLOEXEC")  # names: Windows can still import this module


class ProblemLog:
    """Logs a problem with one thing (a file or a box) of one account once per level. One that stays,
    or comes and goes for whatever reason, stays quiet until it has been gone for
    ``PROBLEM_GONE_S``. The limit of ``MAX_PROBLEMS`` is per account and not overall, so no account
    can flood the log or hide another's problem. It also limits the total. Thread-safe."""

    def __init__(self, logger: logging.Logger, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._logger = logger
        self._monotonic = monotonic
        self._seen: dict[str, dict[tuple[str, int], float]] = {}  # per account, so its size never costs others
        self._lock = threading.Lock()

    def report(self, account: str, what: str, problem: str, level: int = logging.WARNING) -> None:
        with self._lock:
            now = self._monotonic()
            seen = {key: at for key, at in self._seen.get(account, {}).items() if now - at < PROBLEM_GONE_S}
            self._seen[account] = seen
            if (what, level) not in seen and len(seen) >= MAX_PROBLEMS:
                what, problem = "more problems", "not logged one by one"
            known = (what, level) in seen
            seen[what, level] = now
        if not known:
            self._logger.log(level, "measurement registry: %s: %s: %s", account, what, problem)


class _Bad(Exception):
    """Why a file or folder is ignored: a fixed text, never a value from it."""


@dataclass(frozen=True)
class Window:
    account: str
    box: str
    until: float


@dataclass(frozen=True)
class MeasureRegistry:
    declared: tuple[tuple[str, str, str], ...] = ()  # (account, box, normalised address)
    windows: tuple[Window, ...] = ()  # state "open"; the caller's clock says whether they still are
    boxes: dict[str, frozenset[str]] = field(init=False)  # box -> its addresses
    accounts_of: dict[str, frozenset[str]] = field(init=False)  # box -> who declares it

    def __post_init__(self) -> None:
        object.__setattr__(self, "boxes", _grouped((box, address) for _, box, address in self.declared))
        object.__setattr__(self, "accounts_of", _grouped((box, account) for account, box, _ in self.declared))

    def windows_at(self, hosts: Set[str], latest: float = math.inf) -> dict[str, dict[str, Window]]:
        """``host -> account -> window`` for *hosts* only (the machines'), so neither its size nor a
        lookup depends on what others declare. Each account has one window per host, however many names
        it declares for it: the one that ends last, without those that end after *latest*. The caller
        compares its ``until``."""
        found: dict[str, dict[str, Window]] = {}
        for window in self.windows:
            if window.until > latest:
                continue
            for host in self.boxes.get(window.box, frozenset()) & hosts:  # the shorter one is gone through
                at_host = found.setdefault(host, {})
                if window.account not in at_host or at_host[window.account].until < window.until:
                    at_host[window.account] = window
        return found


def _grouped(pairs: Iterable[tuple[str, str]]) -> dict[str, frozenset[str]]:
    groups: dict[str, set[str]] = {}
    for key, value in pairs:
        groups.setdefault(key, set()).add(value)
    return {key: frozenset(values) for key, values in groups.items()}


def current_account() -> str | None:
    """The unix account this process runs as: its folder in the registry, as airuleset names it.
    None when it has no usable name (then no window is its own, and it has no folder)."""
    import pwd  # POSIX only; imported here so Windows can still import this module

    try:
        name = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return None
    return name if _NAME_RE.fullmatch(name) else None


# -- addresses and machines ------------------------------------------------------------------


def normalize_address(address: str) -> str | None:
    """An IP address in its canonical form (an IPv4-mapped one as IPv4), or a lower-case host name
    without its final dot. None when it is neither."""
    text = address[1:-1] if address.startswith("[") and address.endswith("]") else address
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        name = text.lower().removesuffix(".")
        return name if _HOST_RE.fullmatch(name) else None
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def machine_host(url: str) -> str | None:
    """The host in a machine's url, normalised like a declared address."""
    try:
        host = urlsplit(url).hostname
    except ValueError:  # "http://[bad/mcp"
        return None
    return normalize_address(host) if host else None


def match_boxes(registry: MeasureRegistry, urls: Mapping[str, str], problems: ProblemLog) -> dict[str, str]:
    """``box -> machine`` for each box that matches exactly one machine, which matches only that
    box. Anything else is never guessed: a double match is a configuration error (logged), and a
    box without a machine is only noted. Each is logged under every account that declares the box."""
    machines_at = _grouped((host, name) for name, url in urls.items() if (host := machine_host(url)) is not None)
    machines_of = {
        box: frozenset(name for address in addresses for name in machines_at.get(address, ()))
        for box, addresses in registry.boxes.items()
    }
    boxes_of = _grouped((name, box) for box, names in machines_of.items() for name in names)
    shown = {name: _some(found) for name, found in boxes_of.items()}  # once: many boxes may share one
    matched = {}
    for box, names in machines_of.items():
        shared = sorted(name for name in names if len(boxes_of[name]) > 1)
        if len(names) == 1 and not shared:
            matched[box] = next(iter(names))
            continue
        level = logging.ERROR
        if not names:
            problem, level = "matches no machine", logging.INFO
        elif len(names) > 1:
            problem = f"configuration error, it matches several machines ({_some(names)})"
        else:
            problem = f"configuration error, {shared[0]} also matches other boxes ({shown[shared[0]]})"
        for account in sorted(registry.accounts_of[box]):
            problems.report(account, f"box {box}", f"{problem}: it is not in the call counter", level)
    return matched


def _some(names: frozenset[str], limit: int = 5) -> str:
    shown = sorted(names)[:limit]
    return ", ".join(shown) + (f" and {len(names) - limit} more" if len(names) > limit else "")


# -- reading ---------------------------------------------------------------------------------


def read_registry(root: Path, problems: ProblemLog) -> MeasureRegistry:
    """The registry as it is now. What cannot be used is left out and reported, and nothing it finds
    makes it raise. It can still hang on a broken file system, so the callers limit how long they wait."""
    declared: list[tuple[str, str, str]] = []
    windows: list[Window] = []
    try:
        with _opened(str(root), None, follow=True) as root_fd:
            for name in _names(root_fd, MAX_ACCOUNTS, folders=True):
                _Account(name, problems).read(root_fd, declared, windows)
    except (_Bad, OSError) as exc:
        problems.report("registry", str(root), f"cannot be read ({_reason(exc)})")
    return MeasureRegistry(tuple(declared), tuple(windows))


class _Account:
    """One account's files, read within its own limits."""

    def __init__(self, name: str, problems: ProblemLog) -> None:
        self.name = name
        self._problems = problems
        self._bytes_left = MAX_ACCOUNT_BYTES

    def read(self, root_fd: int, declared: list[tuple[str, str, str]], windows: list[Window]) -> None:
        with self._ignoring("its folder"), _opened(self.name, root_fd) as account_fd:
            with self._ignoring("boxes.json"):
                self._boxes(self._json(account_fd, "boxes.json"), declared)
            with self._ignoring("windows"), _opened("windows", account_fd) as windows_fd:
                for box in _names(windows_fd, MAX_WINDOWS, suffix=".json"):
                    with self._ignoring(f"windows/{box}.json"):
                        until = _parse_window(self._json(windows_fd, box + ".json"))
                        if until is not None:
                            windows.append(Window(self.name, box, until))

    @contextmanager
    def _ignoring(self, what: str):
        try:
            yield
        except FileNotFoundError:
            pass  # not there (yet, or any more): normal
        except (_Bad, OSError) as exc:
            self._problems.report(self.name, what, f"ignored ({_reason(exc)})")

    def _json(self, parent: int, name: str) -> object:
        data = _read_file(parent, name, min(MAX_FILE_BYTES, self._bytes_left))
        self._bytes_left -= len(data)
        try:
            return json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            raise _Bad("not valid JSON") from None

    def _boxes(self, data: object, declared: list[tuple[str, str, str]]) -> None:
        boxes = data.get("boxes") if isinstance(data, dict) else None
        if not isinstance(boxes, dict):
            raise _Bad('not {"boxes": {...}}')
        left = MAX_ADDRESSES
        if len(boxes) > MAX_BOXES:
            self._problems.report(self.name, "boxes.json, the rest", f"ignored (more than {MAX_BOXES} boxes)")
        for box, spec in itertools.islice(boxes.items(), MAX_BOXES):
            named = _NAME_RE.fullmatch(box)
            with self._ignoring(f"boxes.json, box {box}" if named else "boxes.json, a box"):
                if not named:
                    raise _Bad("its name is not valid")
                addresses = _parse_addresses(spec, left)
                left -= len(addresses)
                declared.extend((self.name, box, address) for address in addresses)


def _reason(exc: Exception) -> str:
    if isinstance(exc, OSError):  # strerror only: str(exc) also names the path
        return exc.strerror or type(exc).__name__
    return str(exc)


@contextmanager
def _opened(name: str, parent: int | None, *, follow: bool = False):
    flags = os.O_RDONLY | (0 if follow else os.O_NOFOLLOW)
    for flag in _DIR_FLAGS:
        flags |= getattr(os, flag)
    fd = os.open(name, flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _names(fd: int, limit: int, *, folders: bool = False, suffix: str = "") -> list[str]:
    """The usable names in a folder without *suffix*, sorted. Any other name is not ours to judge (a
    temp file of a write in progress); too many of either make the whole folder unusable."""
    names = []
    with os.scandir(fd) as entries:
        for seen, entry in enumerate(entries, start=1):
            if seen > MAX_ENTRIES:
                raise _Bad(f"more than {MAX_ENTRIES} entries")
            name = entry.name.removesuffix(suffix)
            if not entry.name.endswith(suffix) or not _NAME_RE.fullmatch(name):
                continue
            if not folders or entry.is_dir(follow_symlinks=False):
                names.append(name)
    if len(names) > limit:
        raise _Bad(f"more than {limit} of them")
    return sorted(names)


def _read_file(parent: int, name: str, limit: int) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _Bad("not a regular file")
        data = b""
        if info.st_size <= limit:  # a file that is too big is not even read
            # closefd=False: open() refuses a folder without closing the descriptor it was given
            with open(fd, "rb", closefd=False) as handle:
                data = handle.read(limit + 1)  # it may have grown
    finally:
        os.close(fd)
    if max(info.st_size, len(data)) > limit:
        raise _Bad(f"over the size limit ({MAX_FILE_BYTES} bytes, {MAX_ACCOUNT_BYTES} for the whole account)")
    return data


def _parse_addresses(spec: object, limit: int) -> set[str]:
    """One box's addresses, normalised."""
    addresses = spec.get("addresses") if isinstance(spec, dict) else None
    if not isinstance(addresses, list) or not addresses:
        raise _Bad("it has no list of addresses")
    if len(addresses) > limit:
        raise _Bad(f"more than {MAX_ADDRESSES} addresses in this account's file")
    found = {normalize_address(address) if isinstance(address, str) else None for address in addresses}
    if None in found:
        raise _Bad("an address is not valid")
    return found


def _parse_window(data: object) -> float | None:
    """The end of an open window; None for a window in another state."""
    if not isinstance(data, dict) or not isinstance(data.get("state"), str):
        raise _Bad("not a window with a state")
    if data["state"] != "open":
        return None
    until = data.get("until")
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        raise _Bad("'until' is not a number")
    try:
        end = float(until)
    except OverflowError:
        end = math.inf
    if not math.isfinite(end):
        raise _Bad("'until' is not a finite number")
    return end
