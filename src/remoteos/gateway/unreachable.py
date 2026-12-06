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
    if isinstance(exc, httpx2.ConnectTimeout) or codes & _OFFLINE_ERRNOS:
        return OFFLINE
    return NO_REPLY


def last_answered(status_file: Path | None, machine: str) -> str | None:
    """When ``check`` last saw *machine* answer, in local time, or None when that is not known.

    The status file is ``check``'s; anything unexpected in it only drops this detail (logged)."""
    if status_file is None:
        return None
    try:
        with status_file.open("rb") as handle:
            raw = handle.read(_MAX_STATUS_BYTES + 1)
        if len(raw) > _MAX_STATUS_BYTES:
            raise ValueError("status file too large")
        record = json.loads(raw).get("machines", {}).get(machine, {})
        stamp = record.get("last_ok") if isinstance(record, dict) else None
        if not isinstance(stamp, str):
            return None
        when = _dt.datetime.fromisoformat(stamp)
        if when.tzinfo is None:
            return None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError, RecursionError) as exc:
        logger.warning("unreachable: status file %s unusable (%s)", status_file, type(exc).__name__)
        return None
    return when.astimezone().strftime("%Y-%m-%d %H:%M %Z")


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
