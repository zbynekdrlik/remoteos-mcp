"""Why the gateway could not reach a machine, as one fixed tag in the 503 text (#158).

The consumer gets ``Machine 'X' is unreachable through the gateway (<Class>) [<tag>]: <words>``.
The prefix is the one consumers and airuleset's hooks already match; the tag says what kind of
fault it is, so a switched-off box is no longer an owner question (airuleset#1422):

- ``[offline]``: connect timeout, or no route to the host (EHOSTUNREACH / ENETUNREACH / EHOSTDOWN):
  the host gives no answer at all. A firewall that drops the port looks the same, so the text says
  "no answer", not "powered off" for certain. Adds when ``check`` last saw the machine answer.
- ``[agent-down]``: connection refused: the host is up, nothing listens on the agent's port.
- ``[dns]``: the machine's host name does not resolve.
- ``[no-reply]``: any other request error before the machine answered.

The cause is read from the exception chain (httpx2 -> httpcore -> anyio -> the socket errors of
each attempt), never from the message text. A refusal wins over "no route": with several
addresses, one that refuses proves a live host.
"""

from __future__ import annotations

import datetime as _dt
import errno
import json
import logging
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

logger = logging.getLogger(__name__)

OFFLINE = "offline"
AGENT_DOWN = "agent-down"
DNS = "dns"
NO_REPLY = "no-reply"

_OFFLINE_ERRNOS = frozenset({errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ETIMEDOUT})
_MAX_CHAIN = 64  # an exception chain is short; a cycle or a huge group must not loop
_MAX_STATUS_BYTES = 4 * 1024 * 1024


def _chain(exc: BaseException) -> list[BaseException]:
    """*exc* and everything under it: causes, contexts and the members of exception groups."""
    found: list[BaseException] = []
    seen: set[int] = set()
    todo = [exc]
    while todo and len(found) < _MAX_CHAIN:
        current = todo.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        todo.extend(getattr(current, "exceptions", None) or ())
        # Both links: httpcore's ConnectError holds the socket error only as a __context__ with
        # __suppress_context__ set (measured 6.12.2026), so skipping either would lose it. An
        # earlier handled error (the stale-connection retry's first attempt) is a RemoteProtocolError /
        # ReadError, which never carries a refusal, a resolver error or a no-route errno.
        todo.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return found


def cause_of(exc: BaseException) -> str:
    """The tag for a request error raised before the machine answered."""
    chain = _chain(exc)
    if any(isinstance(e, socket.gaierror) for e in chain):
        return DNS
    codes = {e.errno for e in chain if isinstance(e, OSError) and isinstance(e.errno, int)}
    if any(isinstance(e, ConnectionRefusedError) for e in chain) or errno.ECONNREFUSED in codes:
        return AGENT_DOWN
    if any(isinstance(e, (httpx2.ConnectTimeout, TimeoutError)) for e in chain) or codes & _OFFLINE_ERRNOS:
        return OFFLINE
    return NO_REPLY


class _StatusCache:
    """``check``'s ``last_ok`` per machine, parsed once per version of the file (#158).

    ``check`` rewrites the file every 10 minutes, so the request path normally costs one ``stat``;
    the read and parse happen only after a change, and the file's size is capped."""

    def __init__(self) -> None:
        self._key: tuple[str, int, int] | None = None
        self._last_ok: dict[str, str] = {}

    def last_ok(self, status_file: Path, machine: str) -> str | None:
        stat = status_file.stat()
        key = (str(status_file), stat.st_mtime_ns, stat.st_size)
        if key != self._key:
            self._last_ok = _read_last_ok(status_file)
            self._key = key
        return self._last_ok.get(machine)


def _read_last_ok(status_file: Path) -> dict[str, str]:
    with status_file.open("rb") as handle:
        raw = handle.read(_MAX_STATUS_BYTES + 1)
    if len(raw) > _MAX_STATUS_BYTES:
        raise ValueError("status file too large")
    machines = json.loads(raw).get("machines")
    if not isinstance(machines, dict):
        return {}
    return {
        name: record["last_ok"]
        for name, record in machines.items()
        if isinstance(record, dict) and isinstance(record.get("last_ok"), str)
    }


_STATUS = _StatusCache()


def last_answered(status_file: Path | None, machine: str) -> str | None:
    """When ``check`` last saw *machine* answer, in local time, or None when that is not known.

    The status file is ``check``'s; anything unexpected in it only drops this detail (logged)."""
    if status_file is None:
        return None
    try:
        stamp = _STATUS.last_ok(status_file, machine)
        if stamp is None:
            return None
        when = _dt.datetime.fromisoformat(stamp)
        if when.tzinfo is None:
            return None
        return when.astimezone().strftime("%Y-%m-%d %H:%M %Z")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError, RecursionError, OverflowError) as exc:
        logger.warning("unreachable: status file %s unusable (%s)", status_file, type(exc).__name__)
        return None


def describe(machine: str, url: str, exc: BaseException, status_file: Path | None) -> str:
    """The consumer's 503 text."""
    cause = cause_of(exc)
    prefix = f"Machine '{machine}' is unreachable through the gateway ({type(exc).__name__}) [{cause}]: "
    if cause == OFFLINE:
        text = "the host gives no answer (switched off, asleep or off the network)"
        seen = last_answered(status_file, machine)
        return prefix + text + (f"; last answered {seen}" if seen else "")
    if cause == AGENT_DOWN:
        return prefix + "the host is up but its MCP agent refuses the connection"
    if cause == DNS:
        try:
            host = urlsplit(url).hostname or "?"
        except ValueError:
            host = "?"
        return prefix + f"its host name {host} does not resolve"
    return prefix + "the machine did not answer the request"
