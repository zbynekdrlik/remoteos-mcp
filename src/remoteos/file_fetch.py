"""The FileFetch tool's download (#180): one https URL into a file, checked against a sha256.

A session without ``remoteos-call`` can still move a file without base64-encoding it by hand: it
publishes the file at an https URL (``airuleset.py share``) and the machine pulls it.

- **https only**, for the URL and for every redirect. ``urlopen`` also opens ``file://`` and
  ``ftp://`` (see ``scrape``).
- **The URL is the caller's; a redirect is the server's.** The URL may point anywhere (FileFetch is a
  tier-3 tool, like Shell), but every redirect must resolve to public addresses only: an outside
  server must not steer the box at its own LAN. The check and the connection resolve separately, so
  a DNS answer that changes in between (rebinding) is not caught (same limit as Scrape).
- **At most** ``FETCH_MAX_BYTES``: a ``Content-Length`` over it fails before a byte is written, and
  the body is counted while it streams. A redirect's own body is never read (``scrape``'s handler
  closes it).
- **sha256 is mandatory.** The body goes to ``<path>.part`` (started with an existing target's mode,
  so a private file's content never sits in a world-readable one) while it is hashed; only a match
  is moved over ``path`` (``file_transfer.replace_file``, ``put``'s own last step). Any failure
  removes the ``.part``; the target is never touched.
- Logs carry sizes and exception types, never the URL or the path (#31).
"""

from __future__ import annotations

import hashlib
import logging
import re
import ssl
import time
import urllib.parse
import urllib.request
from pathlib import Path

from remoteos import __version__
from remoteos.file_transfer import replace_file, start_file_like
from remoteos.scrape import refuse_private

log = logging.getLogger("remoteos.file_fetch")

FETCH_MAX_BYTES = 512 * 1024 * 1024
FETCH_DEFAULT_TIMEOUT_S = 300
FETCH_MAX_TIMEOUT_S = 3600  # under the gateway's 3700 s upstream read timeout
_READ_TIMEOUT_S = 30  # one socket read; the whole run is bounded by the call's timeout
_PIECE_BYTES = 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REDIRECT_REFUSAL = "refusing a redirect to a private or local address"


def check_sha256(sha256: str) -> str:
    """The digest in lower case, or ``ValueError`` (64 hex characters, nothing else)."""
    digest = sha256.strip().lower()
    if not _SHA256.fullmatch(digest):
        raise ValueError("sha256 must be 64 hex characters (the file's SHA-256)")
    return digest


def _check_https(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("only https:// URLs can be fetched")


class _PublicHttpsRedirects(urllib.request.HTTPRedirectHandler):
    """Every redirect: https, and public addresses only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()  # http_error_30x reads the 30x body unbounded after this returns
        _check_https(newurl)
        refuse_private(newurl, refusal=_REDIRECT_REFUSAL, tool="FileFetch")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _too_big() -> ValueError:
    return ValueError(f"the file is larger than {FETCH_MAX_BYTES} bytes ({FETCH_MAX_BYTES // (1024 * 1024)} MiB)")


def _stream(resp, part: Path, deadline: float, timeout: int) -> tuple[str, int]:
    """Write *resp*'s body to *part* while hashing it; the cap and the deadline apply to every piece."""
    length = resp.headers.get("Content-Length")
    if length is not None and length.strip().isdigit() and int(length) > FETCH_MAX_BYTES:
        raise _too_big()
    digest = hashlib.sha256()
    size = 0
    with part.open("wb") as handle:
        while piece := resp.read(_PIECE_BYTES):
            size += len(piece)
            if size > FETCH_MAX_BYTES:
                raise _too_big()
            if time.monotonic() > deadline:
                raise TimeoutError(f"the download took longer than {timeout} seconds")
            digest.update(piece)
            handle.write(piece)
    return digest.hexdigest(), size


def fetch(url: str, path: str, sha256: str, timeout: int = FETCH_DEFAULT_TIMEOUT_S) -> tuple[str, int]:
    """Download *url* to *path* when its SHA-256 is *sha256*; returns (digest, size)."""
    expected = check_sha256(sha256)
    _check_https(url)
    if isinstance(timeout, bool) or not 1 <= timeout <= FETCH_MAX_TIMEOUT_S:
        raise ValueError(f"timeout must be 1 to {FETCH_MAX_TIMEOUT_S} seconds")
    deadline = time.monotonic() + timeout
    target = Path(path)
    if target.is_dir():
        raise IsADirectoryError(f"{path} is a directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    start_file_like(part, str(target))
    opener = urllib.request.build_opener(
        _PublicHttpsRedirects(), urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
    request = urllib.request.Request(url, headers={"User-Agent": f"remoteos-mcp/{__version__}"})
    log.info("FileFetch start (timeout %d s, cap %d bytes)", timeout, FETCH_MAX_BYTES)
    try:
        with opener.open(request, timeout=_READ_TIMEOUT_S) as resp:
            log.debug("FileFetch answer: HTTP %s, redirected: %s", resp.status, resp.url != url)
            digest, size = _stream(resp, part, deadline, timeout)
        if digest != expected:
            raise ValueError(
                f"sha256 mismatch: expected {expected}, the download is {digest} ({size} bytes); {path} is unchanged"
            )
        replace_file(part, path)
    except BaseException as exc:
        part.unlink(missing_ok=True)
        log.warning("FileFetch failed: %s", type(exc).__name__)  # never the URL or the path (#31)
        raise
    log.info("FileFetch wrote %d bytes", size)
    return digest, size
