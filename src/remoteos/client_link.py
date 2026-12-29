"""Client mode (#226): the agent keeps an OUTGOING connection to dev1, so it is reachable from any network.

On only when a client URL is configured: ``REMOTEOS_CLIENT_URL``, else the one-line file ``client-url``
that an enrolling install writes next to the agent's config (an update never touches that file).

One control WebSocket stays open. For each connection the gateway wants, dev1 sends ``{"open": <id>}``;
the agent dials a second WebSocket with that id and joins it with ITS OWN server on this machine, never
with another address. Every request still needs the machine key: the link is a road, not a permission.

It runs in a daemon thread with its own event loop, so a fault here never touches the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import re
import ssl
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

import truststore
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from remoteos import __version__
from remoteos.client_proof import (
    ALIVE_S,
    CONTROL_PATH,
    DATA_PATH,
    OPEN_HEADER,
    PROOF_HEADER,
    REFUSED_NOT_NEEDED,
    REFUSED_UNKNOWN,
    client_proof,
)

logger = logging.getLogger("remoteos.client_link")

ENV_URL = "REMOTEOS_CLIENT_URL"
URL_FILE = "client-url"
_OPEN_ID = re.compile(r"[0-9a-f]{32}")
_CHUNK = 64 * 1024
_FIRST_DELAY_S = 2.0
# The longest pause after each kind of failure. An unknown key becomes known when the box is accepted,
# and a machine with an ordinary address may be switched to client mode, so neither is ever final.
_MAX_DELAY_S = 60.0
_MAX_DELAY_REFUSED_S = {REFUSED_UNKNOWN: 300.0, REFUSED_NOT_NEEDED: 3600.0}
_STABLE_S = 60.0  # a link that lived this long starts again with the first delay
# A notebook that slept or changed its network has a dead connection that looks alive: pings find it.
_PING_S = 20.0
_MAX_STREAMS = 64


def url_ok(url: str) -> bool:
    """A ``wss://host[:port]`` base (``ws`` to this machine only, for the tests): no user, path or query."""
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return False
    if not host or parts.username is not None or parts.path not in ("", "/") or parts.query or parts.fragment:
        return False
    return parts.scheme == "wss" or (parts.scheme == "ws" and host == "127.0.0.1")


def configured_url(folders: Iterable[Path] | None = None) -> str | None:
    """The client URL of this machine, or None: no client mode. A bad value is logged, never used."""
    source, value = ENV_URL, os.environ.get(ENV_URL, "").strip()
    if not value:
        if folders is None:
            folders = [Path.home() / ".remoteos-mcp"]
            if sys.platform.startswith("linux"):  # on Windows it is C:\\etc, which any local user can make
                folders.append(Path("/etc/remoteos-mcp"))
        for folder in folders:
            path = folder / URL_FILE
            try:
                source, value = str(path), path.read_text(encoding="utf-8-sig").strip()
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                logger.warning("client link: %s cannot be read (%s)", path, type(exc).__name__)
                continue
            if value:
                break
    if not value:
        return None
    if not url_ok(value):
        logger.warning("client link: %s holds no wss://host URL: client mode stays off", source)
        return None
    return value.rstrip("/")


def local_target(host: str, port: int) -> tuple[str, int]:
    """Where this machine's own server listens, seen from this machine."""
    return ("127.0.0.1" if host in ("0.0.0.0", "", "localhost") else "::1" if host == "::" else host), port


class ClientLink:
    def __init__(self, url: str, key: str, target: tuple[str, int], *, first_delay: float = _FIRST_DELAY_S) -> None:
        self._url, self._target, self._first_delay = url, target, first_delay
        self._headers = {PROOF_HEADER: client_proof(key)}
        # The system's own verification: a new Windows loads a root certificate only when it checks one,
        # so Python's copy of the store can lack it.
        self._tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if url.startswith("wss:") else None
        self._streams: set[asyncio.Task] = set()

    def _connect(self, path: str, headers: dict[str, str], *, ping_timeout: float | None) -> connect:
        return connect(
            self._url + path,
            additional_headers={**self._headers, **headers},
            user_agent_header=f"remoteos-mcp/{__version__}",  # Cloudflare refuses python's default
            compression=None,
            **({"ssl": self._tls} if self._tls is not None else {}),
            open_timeout=15,
            close_timeout=5,
            ping_interval=_PING_S,
            ping_timeout=ping_timeout,
            happy_eyeballs_delay=0.25,  # a network with a dead IPv6 route: IPv4 is tried next to it
            max_size=256 * 1024,
        )

    async def run(self) -> None:
        """Keep the control connection for as long as the server runs."""
        try:
            await self._own_server_up()
            await self._keep_linked()
        finally:
            for task in list(self._streams):
                task.cancel()
            await asyncio.gather(*self._streams, return_exceptions=True)

    async def _own_server_up(self) -> None:
        """The link starts next to the server: linked any earlier, the first calls would find nobody."""
        while True:
            try:
                _, writer = await asyncio.open_connection(*self._target)
            except OSError:
                await asyncio.sleep(0.25)
                continue
            writer.close()
            return

    async def _keep_linked(self) -> None:
        delay, loop = self._first_delay, asyncio.get_running_loop()
        while True:
            started, longest = loop.time(), _MAX_DELAY_S
            try:
                async with self._connect(CONTROL_PATH, {}, ping_timeout=_PING_S) as control:
                    logger.info("client link: connected to %s", self._url)
                    alive = asyncio.create_task(_say_alive(control))
                    try:
                        await self._serve(control)
                    finally:
                        alive.cancel()
                logger.info("client link: closed by dev1")
            except InvalidStatus as exc:
                status = exc.response.status_code
                longest = _MAX_DELAY_REFUSED_S.get(status, _MAX_DELAY_S)
                logger.info("client link: refused (HTTP %d)", status)
            except Exception as exc:  # no network, DNS, TLS, a dead link: whatever it was, try again
                logger.info("client link: down (%s)", type(exc).__name__)
            if loop.time() - started >= _STABLE_S:
                delay = self._first_delay
            await asyncio.sleep(min(delay, longest) * random.uniform(0.7, 1.3))
            delay = min(delay * 2, longest)

    async def _serve(self, control: ClientConnection) -> None:
        async for message in control:
            try:
                open_id = json.loads(message)["open"]
            except (ValueError, KeyError, TypeError):
                continue  # a later version's message
            if not isinstance(open_id, str) or not _OPEN_ID.fullmatch(open_id):
                continue
            if len(self._streams) >= _MAX_STREAMS:
                logger.warning("client link: %d connections are open, one more was not made", _MAX_STREAMS)
                await _say(control, {"failed": open_id})
                continue
            task = asyncio.create_task(self._stream(control, open_id))
            self._streams.add(task)
            task.add_done_callback(self._streams.discard)

    async def _stream(self, control: ClientConnection, open_id: str) -> None:
        """One connection of the gateway, joined with this machine's own server."""
        try:
            reader, writer = await asyncio.open_connection(*self._target)
        except OSError as exc:
            logger.warning("client link: the own server does not answer (%s)", type(exc).__name__)
            await _say(control, {"failed": open_id})  # so dev1 does not wait for it
            return
        try:
            # Pings keep an idle connection open on its way (a tool can be silent for minutes), but a late
            # pong ends nothing: on a slow network it waits behind the data.
            async with self._connect(DATA_PATH, {OPEN_HEADER: open_id}, ping_timeout=None) as data:
                await _join(data, reader, writer)
        except Exception as exc:
            logger.info("client link: a connection failed (%s)", type(exc).__name__)
            await _say(control, {"failed": open_id})  # ignored when it was open already
        finally:
            writer.close()


async def _say(control: ClientConnection, message: dict) -> None:
    with contextlib.suppress(ConnectionClosed):
        await control.send(json.dumps(message))


async def _say_alive(control: ClientConnection) -> None:
    while True:
        await asyncio.sleep(ALIVE_S)
        await _say(control, {"alive": True})


async def _join(data: ClientConnection, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async def outgoing() -> None:
        while chunk := await reader.read(_CHUNK):
            await data.send(chunk)

    async def incoming() -> None:
        async for chunk in data:
            if isinstance(chunk, bytes):
                writer.write(chunk)
                await writer.drain()

    async def alive() -> None:  # an empty message: dev1 ends a connection that is silent for SILENT_S
        while True:
            await asyncio.sleep(ALIVE_S)
            await data.send(b"")

    tasks = [asyncio.create_task(part()) for part in (outgoing, incoming, alive)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if (error := task.exception()) is not None and not isinstance(error, (ConnectionClosed, OSError)):
                raise error
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def start(key: str | None, host: str, port: int, *, tls: bool) -> threading.Thread | None:
    """Start client mode when this machine is set up for it. Never raises: the server must run anyway."""
    try:
        url = configured_url()
        if url is None:
            return None
        if not key or tls:
            logger.warning("client link: off, it needs an auth key and a server without its own TLS")
            return None
        link = ClientLink(url, key, local_target(host, port))
        thread = threading.Thread(target=lambda: asyncio.run(link.run()), name="client-link", daemon=True)
        thread.start()
        return thread
    except Exception as exc:
        logger.error("client link: off, it could not start (%s)", type(exc).__name__)
        return None
