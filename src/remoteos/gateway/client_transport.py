"""How dev1 reaches a machine in client mode (#226): through the unix socket of its link.

Such a machine's key-store url is ``http://<id>.client.invalid/mcp``. ``.invalid`` never resolves, so a
component without this transport fails closed instead of sending the machine key somewhere. A unix
socket in a 0700 folder and not a loopback port: any other account on dev1 could take a free port and
be handed the key.
"""

from __future__ import annotations

import errno
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

CLIENT_SUFFIX = ".client.invalid"
DEFAULT_CLIENT_DIR = Path.home() / ".local" / "state" / "remoteos-gateway" / "client"
_ID = re.compile(r"[0-9a-f]{8}")


def client_dir() -> Path:
    return Path(os.environ.get("REMOTEOS_GATEWAY_CLIENT_DIR") or DEFAULT_CLIENT_DIR).expanduser()


def client_url(link_id: str) -> str:
    return f"http://{link_id}{CLIENT_SUFFIX}/mcp"


def link_id_of(url: str) -> str | None:
    """The link id in a client-mode url, None for an ordinary one."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return None
    if not host.endswith(CLIENT_SUFFIX):
        return None
    link_id = host[: -len(CLIENT_SUFFIX)]
    return link_id if _ID.fullmatch(link_id) else None


def socket_path(link_id: str) -> Path:
    if not _ID.fullmatch(link_id):
        raise ValueError("not a link id")
    return client_dir() / f"{link_id}.sock"


class ClientTransport(httpx2.AsyncBaseTransport):
    """One pool per connected machine. Mounted for ``*.client.invalid`` only."""

    def __init__(self, limits: httpx2.Limits) -> None:
        self._limits = limits
        self._pools: dict[str, httpx2.AsyncHTTPTransport] = {}

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        link_id = link_id_of(str(request.url))
        if link_id is None:
            raise httpx2.ConnectError("not a client-mode address", request=request)
        pool = self._pools.get(link_id)
        if pool is None:
            pool = httpx2.AsyncHTTPTransport(uds=str(socket_path(link_id)), limits=self._limits)
            self._pools[link_id] = pool
        try:
            return await pool.handle_async_request(request)
        except httpx2.ConnectError:
            pass
        # No socket, or one nobody listens on: the machine is not connected. Raised outside the except
        # block, so that "refused" is not in the chain: unreachable.py would read it as a live host.
        raise httpx2.ConnectError("the machine is not connected", request=request) from OSError(
            errno.EHOSTUNREACH, "the machine is not connected"
        )

    async def aclose(self) -> None:
        for pool in self._pools.values():
            await pool.aclose()


def client_mounts(limits: httpx2.Limits | None = None) -> dict[str, httpx2.AsyncBaseTransport]:
    """The ``mounts`` of every http client that talks to machines."""
    return {f"all://*{CLIENT_SUFFIX}": ClientTransport(limits or httpx2.Limits(max_keepalive_connections=0))}
