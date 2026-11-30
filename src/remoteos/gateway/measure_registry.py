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
- All limits are per account, so one account cannot use up another's share.
- Every value is checked. A bad file is ignored on its own, and ``read_registry`` never raises for
  what it finds.
- Each problem is logged once (``ProblemLog``). Its text never holds a value from a file: no
  address, no ``decision``.

A machine belongs to a box when the host in its url is one of the box's declared addresses,
compared as text. There is no DNS lookup: it would add a network dependency, and a name can point
elsewhere later. A box that the gateway knows under another address must declare that address too.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_MEASURE_ROOT = Path("/var/lib/airuleset/measure")

MAX_FILE_BYTES = 64 * 1024
MAX_ACCOUNTS = 256
MAX_ENTRIES = 512  # names looked at in one folder, whatever they are
MAX_WINDOWS = 128  # per account; a closed window's file stays, so about one per box
MAX_BOXES = 128  # per account
MAX_ADDRESSES = 16  # per box and account
MAX_PROBLEMS = 20  # logged per account (ProblemLog)
PROBLEM_GONE_S = 3600.0  # a problem that comes back is logged again only after this long without it

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")  # airuleset's rule for an account and a box
_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9._-]{0,251}[a-z0-9])?")
_DIR_FLAGS = ("O_DIRECTORY", "O_NONBLOCK", "O_CLOEXEC")  # names: Windows can still import this module


class ProblemLog:
    """Logs each distinct problem once. One that stays, or comes and goes, stays quiet until it has
    been gone for ``PROBLEM_GONE_S``. At most ``MAX_PROBLEMS`` per *group* (an account, mostly), so
    one account can neither flood the log nor hide another's problem. Thread-safe."""

    def __init__(self, logger: logging.Logger, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._logger = logger
        self._monotonic = monotonic
        self._seen: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def report(self, group: str, problem: str, level: int = logging.WARNING) -> None:
        with self._lock:
            now = self._monotonic()
            self._seen = {key: at for key, at in self._seen.items() if now - at < PROBLEM_GONE_S}
            key = (group, problem)
            if key not in self._seen and sum(seen[0] == group for seen in self._seen) >= MAX_PROBLEMS:
                key = (group, "has more problems than are logged here")
            known = key in self._seen
            self._seen[key] = now
        if not known:
            self._logger.log(level, "measurement registry: %s: %s", *key)


class _Bad(Exception):
    """Why a file or folder is ignored: a fixed text, never a value from it."""


@dataclass(frozen=True)
class Window:
    account: str
    box: str
    until: float


@dataclass(frozen=True)
class MeasureRegistry:
    boxes: dict[str, frozenset[str]] = field(default_factory=dict)  # box -> its addresses, normalised
    windows: tuple[Window, ...] = ()  # state "open"; the caller's clock says whether they still are
    _boxes_at: dict[str, frozenset[str]] = field(init=False, repr=False, compare=False)
    _windows_on: dict[str, tuple[Window, ...]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "_boxes_at", _grouped((address, box) for box, found in self.boxes.items() for address in found)
        )
        windows: dict[str, tuple[Window, ...]] = {}
        for window in self.windows:
            windows[window.box] = (*windows.get(window.box, ()), window)
        object.__setattr__(self, "_windows_on", windows)

    def holders(self, host: str | None, now: float, latest: float = math.inf) -> dict[str, Window]:
        """Who holds the box at *host* at *now*: one window per account, the first by box name, so an
        account that declares many names for one address still counts once. A window that ends after
        *latest* does not count."""
        found: dict[str, Window] = {}
        for box in sorted(self._boxes_at.get(host or "", ())):
            for window in self._windows_on.get(box, ()):
                if now < window.until <= latest:
                    found.setdefault(window.account, window)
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


def match_boxes(
    boxes: Mapping[str, frozenset[str]], urls: Mapping[str, str], problems: ProblemLog
) -> dict[str, str]:
    """``box -> machine`` for each box that matches exactly one machine, which matches only that
    box. Anything else is never guessed: a double match is a configuration error (logged), and a
    box without a machine is only noted."""
    machines_at = _grouped((host, name) for name, url in urls.items() if (host := machine_host(url)) is not None)
    machines_of = {
        box: frozenset(name for address in addresses for name in machines_at.get(address, ()))
        for box, addresses in boxes.items()
    }
    boxes_of = _grouped((name, box) for box, names in machines_of.items() for name in names)
    for name, found in boxes_of.items():
        if len(found) > 1:
            problems.report(
                f"machine {name}",  # its own group: another machine's error is always logged
                f"configuration error, it matches several boxes ({_some(found)}): none is in the call counter",
                logging.ERROR,
            )
    matched = {}
    for box, names in machines_of.items():
        if not names:
            problems.report("unmatched", f"box {box} matches no machine: not in the call counter", logging.INFO)
        elif len(names) > 1:
            problems.report(
                "configuration error",
                f"box {box} matches several machines ({_some(names)}): it is not in the call counter",
                logging.ERROR,
            )
        elif len(boxes_of[next(iter(names))]) == 1:
            matched[box] = next(iter(names))
    return matched


def _some(names: frozenset[str], limit: int = 5) -> str:
    shown = sorted(names)[:limit]
    return ", ".join(shown) + (f" and {len(names) - limit} more" if len(names) > limit else "")


# -- reading ---------------------------------------------------------------------------------


def read_registry(root: Path, problems: ProblemLog) -> MeasureRegistry:
    """The registry as it is now. What cannot be used is left out and reported; nothing it finds
    there makes it raise or wait."""
    boxes: list[tuple[str, str]] = []
    windows: list[Window] = []
    try:
        with _opened(str(root), None, follow=True) as root_fd:
            accounts = _names(root_fd, MAX_ACCOUNTS, folders=True)
            for account in accounts:
                _read_account(root_fd, account, boxes, windows, problems)
    except (_Bad, OSError) as exc:
        problems.report("registry", f"{root} cannot be read ({_reason(exc)})")
    return MeasureRegistry(_grouped(boxes), tuple(windows))


def _read_account(
    root_fd: int, account: str, boxes: list[tuple[str, str]], windows: list[Window], problems: ProblemLog
) -> None:
    def ignored(what: str, exc: Exception) -> None:
        if not isinstance(exc, FileNotFoundError):  # not there (yet, or any more): normal
            problems.report(account, f"{what} is ignored ({_reason(exc)})")

    try:
        with _opened(account, root_fd) as account_fd:
            try:
                boxes.extend(_parse_boxes(_read_json(account_fd, "boxes.json")))
            except (_Bad, OSError) as exc:
                ignored("boxes.json", exc)
            try:
                with _opened("windows", account_fd) as windows_fd:
                    for name in _names(windows_fd, MAX_WINDOWS, suffix=".json"):
                        try:
                            until = _parse_window(_read_json(windows_fd, name + ".json"))
                        except (_Bad, OSError) as exc:
                            ignored(f"windows/{name}.json", exc)
                        else:
                            if until is not None:
                                windows.append(Window(account, name, until))
            except (_Bad, OSError) as exc:
                ignored("windows", exc)
    except OSError as exc:
        ignored("its folder", exc)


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


def _read_json(parent: int, name: str) -> object:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _Bad("not a regular file")
        # closefd=False: open() refuses a folder without closing the descriptor it was given
        with open(fd, "rb", closefd=False) as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise _Bad(f"over {MAX_FILE_BYTES} bytes")
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise _Bad("not valid JSON") from None


def _parse_boxes(data: object) -> list[tuple[str, str]]:
    """The ``(box, normalised address)`` pairs of one account's ``boxes.json``."""
    boxes = data.get("boxes") if isinstance(data, dict) else None
    if not isinstance(boxes, dict):
        raise _Bad('not {"boxes": {...}}')
    if len(boxes) > MAX_BOXES:
        raise _Bad(f"more than {MAX_BOXES} boxes")
    pairs = []
    for box, spec in boxes.items():
        if not _NAME_RE.fullmatch(box):
            raise _Bad("a box name is not valid")
        addresses = spec.get("addresses") if isinstance(spec, dict) else None
        if not isinstance(addresses, list) or not 0 < len(addresses) <= MAX_ADDRESSES:
            raise _Bad(f"a box has no list of 1 to {MAX_ADDRESSES} addresses")
        for address in addresses:
            normal = normalize_address(address) if isinstance(address, str) else None
            if normal is None:
                raise _Bad("an address is not valid")
            pairs.append((box, normal))
    return pairs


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
