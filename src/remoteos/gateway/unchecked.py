"""Machines that ``check`` has skipped for more than a day (#151).

``check`` never contacts a box in a measurement window (``check.hold_machines``). Windows can be
renewed for ever, and one wrong ``boxes.json`` can make a window hold many machines, so the skips
themselves are watched. The status file has, apart from the machine records (a machine that was never
checked has none)::

    "skipped_since": {"win-a": {"since": "<the first skipped run>", "notified": false}}

Only a real check of the machine removes its entry. Windows of changing accounts, a gap without a
run, and a run that failed all keep it. After ``LIMIT`` it is reported once, still without
contacting the box: as ``fleet-unchecked`` to the project's session (``fleet_notice``), or as a plain
message when airuleset has no owner notices. It is retried until it is delivered.
"""

from __future__ import annotations

import datetime as _dt

from remoteos.gateway import owner_notice
from remoteos.gateway.messages import split_to_fit
from remoteos.gateway.owner_notice import Notify
from remoteos.gateway.sleep_rule import LOCAL_ZONE, parse_stamp

SINCE_KEY = "skipped_since"
LIMIT = _dt.timedelta(hours=24)
HINT = (
    "check ich nekontaktuje, lebo ich drží okno merania, takže sa nevie, či fungujú."
    " Kto ich drží: `python3 ~/devel/airuleset/airuleset.py measure window list`."
)


def track(previous: dict, skipped: list[str], moment: _dt.datetime, stamp: str) -> dict[str, dict]:
    """This run's entries: each skipped machine keeps its start, or starts now. A start that is no
    time (a hand edit) or lies in the future (a clock jump) counts as now: it must not stop the alert."""
    known = previous.get(SINCE_KEY)
    entries = {}
    for name in sorted(skipped):
        old = known.get(name) if isinstance(known, dict) else None
        since = parse_stamp(old.get("since")) if isinstance(old, dict) else None
        if since is None or since > moment:
            entries[name] = {"since": stamp, "notified": False}
        else:
            entries[name] = {"since": old["since"], "notified": old.get("notified") is True}
    return entries


def overdue(status: dict) -> dict[str, dict]:
    """The entries without a real check for at least ``LIMIT`` at this run's ``checked_at``."""
    moment, entries = parse_stamp(status.get("checked_at")), status.get(SINCE_KEY)
    if moment is None or not isinstance(entries, dict):
        return {}
    return {name: entry for name, entry in entries.items() if moment - parse_stamp(entry["since"]) >= LIMIT}


def line(name: str, entry: dict) -> str:
    since = parse_stamp(entry["since"]).astimezone(LOCAL_ZONE)
    return f"• {name}: bez kontroly od {since.day}.{since.month}. {since:%H:%M}"


def title(host: str) -> str:
    return f"MCP brána ({host}): stroje viac ako 24 hodín bez kontroly"


def _compose(pending: dict[str, dict], host: str) -> list[tuple[str, list[str]]]:
    """The plain texts, as ``(text, the names it announces)``."""

    def text(names: list[str]) -> str:
        return "\n".join([title(host), *(line(name, pending[name]) for name in names), HINT])

    return [(text(names), names) for names in split_to_fit(pending, lambda names: len(text(names)))]


def announce(status: dict, host: str, notifier: Notify | None) -> bool | None:
    """Send what is owed as plain messages. None when nothing is, else whether all of it went out."""
    pending = {name: entry for name, entry in overdue(status).items() if not entry["notified"]}
    if not pending:
        return None
    sent, done = owner_notice.announce(notifier, pending, lambda group: _compose(group, host))
    for name in done:
        pending[name]["notified"] = True
    return sent
