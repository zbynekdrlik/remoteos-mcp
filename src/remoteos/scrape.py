"""The Scrape tool's fetch: one URL as markdown, bounded and (optionally) public-only (#39).

- Only ``http://`` and ``https://``. ``urlopen`` also opens ``file://`` and ``ftp://``: a tier-2
  Scrape of ``file:///…`` would read files the tier-3 FileRead guards.
- At most ``SCRAPE_MAX_BYTES`` (5 MiB) are read: ``resp.read(cap + 1)``, and a body over the cap is
  an error, never a silent cut. (The old ``resp.read()`` held the whole body in memory first; the
  50 000-character markdown cut came after.) A ``Content-Length`` over the cap fails before reading.
  A redirect's own body is never read: CPython's redirect handler calls a bare ``fp.read()`` on the
  30x response, so ``redirect_request`` closes it first (a closed response reads ``b""``);
  otherwise a 302 with a huge body bypassed the cap (review round 1).
- Private / LAN / loopback addresses are ALLOWED by default: fleet agents scrape LAN pages. With
  ``--scrape-block-private`` (``security.scrape_block_private``) they are refused: the host is
  resolved with ``getaddrinfo`` and EVERY address must be public, for the URL and for each redirect.
  Known limit: the check and the connection resolve separately, so a DNS answer that changes in
  between (rebinding) is not caught.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import urllib.parse
import urllib.request

log = logging.getLogger("remoteos.scrape")

SCRAPE_MAX_BYTES = 5 * 1024 * 1024
MARKDOWN_MAX_CHARS = 50000
TIMEOUT_S = 15

# Set at start-up from --scrape-block-private / security.scrape_block_private.
BLOCK_PRIVATE = False

_SCHEMES = ("http", "https")


def configure(block_private: bool) -> None:
    """Set the server-wide private-address policy (``cli()`` at start-up)."""
    global BLOCK_PRIVATE
    BLOCK_PRIVATE = bool(block_private)


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # an IPv6 zone id is not part of the address
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


_BLOCK_PRIVATE_REFUSAL = "refusing a private or local address (--scrape-block-private is on)"


def refuse_private(url: str, refusal: str = _BLOCK_PRIVATE_REFUSAL, tool: str = "Scrape") -> None:
    """Raise ``ValueError(refusal)`` unless every address ``url``'s host resolves to is public.

    FileFetch (#180) shares it for its redirects, with its own text and log name."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    if not host:
        raise ValueError("the URL has no host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ValueError(f"cannot resolve the host: {e}") from None
    addresses = {info[4][0] for info in infos}
    if not addresses or not all(_is_public(a) for a in addresses):
        log.info("%s refused a private or local address (%d address(es) checked)", tool, len(addresses))
        raise ValueError(refusal)


_SCHEME_REFUSAL = "only http:// and https:// URLs can be scraped"


def _check_scheme(url: str, schemes: tuple[str, ...] = _SCHEMES, refusal: str = _SCHEME_REFUSAL) -> None:
    if urllib.parse.urlsplit(url).scheme.lower() not in schemes:
        raise ValueError(refusal)


class _RefusePrivateRedirects(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect target: scheme, and the private-address policy when it is on.

    FileFetch (#180) uses it with https only, the policy always on and its own texts."""

    def __init__(
        self,
        block_private: bool = True,
        schemes: tuple[str, ...] = _SCHEMES,
        scheme_refusal: str = _SCHEME_REFUSAL,
        private_refusal: str = _BLOCK_PRIVATE_REFUSAL,
        tool: str = "Scrape",
    ) -> None:
        super().__init__()
        self.block_private = block_private
        self.schemes = schemes
        self.scheme_refusal = scheme_refusal
        self.private_refusal = private_refusal
        self.tool = tool

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()  # http_error_30x reads the 30x body unbounded after this returns
        _check_scheme(newurl, self.schemes, self.scheme_refusal)
        if self.block_private:
            refuse_private(newurl, self.private_refusal, self.tool)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def declared_over(resp, cap: int) -> bool:
    """Whether ``resp``'s ``Content-Length`` already says the body is over ``cap`` bytes."""
    length = resp.headers.get("Content-Length")
    return length is not None and length.strip().isdigit() and int(length) > cap


def read_capped(resp, cap: int = SCRAPE_MAX_BYTES) -> bytes:
    """At most ``cap`` bytes of ``resp``; a longer body (or a ``Content-Length`` over it) raises."""
    too_big = ValueError(f"the response is larger than {cap} bytes ({cap // (1024 * 1024)} MiB)")
    if declared_over(resp, cap):
        raise too_big
    body = resp.read(cap + 1)
    if len(body) > cap:
        raise too_big
    return body


def fetch_markdown(url: str, block_private: bool | None = None) -> str:
    """Fetch ``url`` and return it as markdown (``block_private`` defaults to the server's policy)."""
    from markdownify import markdownify

    block = BLOCK_PRIVATE if block_private is None else block_private
    _check_scheme(url)
    if block:
        refuse_private(url)
    opener = urllib.request.build_opener(_RefusePrivateRedirects(block))
    req = urllib.request.Request(url, headers={"User-Agent": "remoteos-mcp/0.3"})
    with opener.open(req, timeout=TIMEOUT_S) as resp:
        html = read_capped(resp).decode("utf-8", errors="replace")
    md = markdownify(html, heading_style="ATX", strip=["script", "style"])
    if len(md) > MARKDOWN_MAX_CHARS:
        md = md[:MARKDOWN_MAX_CHARS] + "\n\n[... truncated]"
    return md
