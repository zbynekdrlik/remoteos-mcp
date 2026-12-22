"""The emergency override of a rig lease (#165), as it travels: one header with the reason.

``remoteos-call`` and the fleet server's ``Call`` send it, ``Gateway.handle`` reads it and takes it out
before the request goes on to the machine. Percent-encoded, because a header is ASCII and a reason may
be Slovak. An empty reason is no override. Stdlib only: ``remoteos-call`` runs on every OS.
"""

from __future__ import annotations

from urllib.parse import quote, unquote

OVERRIDE_HEADER = "x-remoteos-rig-override"
MAX_REASON_CHARS = 200


def clean(text: str, limit: int) -> str:
    """*text* on one line, printable, at most *limit* characters: safe for a log line and a reply."""
    shown = "".join(ch if ch.isprintable() else "?" for ch in " ".join(text[: 10 * limit].split()))
    return shown if len(shown) <= limit else shown[: limit - 3] + "..."


def encode_reason(reason: str) -> str:
    return quote(clean(reason, MAX_REASON_CHARS))


def decode_reason(header: str | None) -> str | None:
    """The reason, or None when there is no override."""
    return clean(unquote(header), MAX_REASON_CHARS) or None if header else None
