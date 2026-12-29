"""dev1's end of client mode (#226): two WebSocket routes in the ``enroll-listen`` app.

- ``/client/control``: a machine's standing link. It must prove that it holds the key of a client-mode
  machine in the key store, or of a registration that still waits (so ``enroll-accept`` can test it).
- ``/client/data``: one connection, made by the machine because the control link asked for it.

While a machine is linked, ``<id>.sock`` exists in the client folder (0700). Whoever connects there (the
gateway, ``check``, ``enroll-accept``: ``client_transport.py``) gets a fresh connection to that machine's
own agent. No key passes through here in a readable field, and nothing here can answer for a machine.

The newest control link of a machine wins: after a network change the old one can look alive for a while.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from starlette.requests import HTTPConnection
from starlette.responses import PlainTextResponse
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from remoteos.client_proof import (
    CONTROL_PATH,
    DATA_PATH,
    OPEN_HEADER,
    PROOF_HEADER,
    REFUSED_NOT_NEEDED,
    REFUSED_UNKNOWN,
    SILENT_S,
    client_proof,
)
from remoteos.gateway.client_transport import client_dir, link_id_of, socket_path
from remoteos.gateway.enroll_queue import EnrollQueue, source_group
from remoteos.gateway.keystore import load_keystore
from remoteos.gateway.registry import MachineSourceError

logger = logging.getLogger("remoteos.gateway.client_listen")

ANSWER_S = 15.0  # how long a linked machine may take to open the connection it was asked for
_CHUNK = 64 * 1024
MAX_STREAMS_PER_LINK = 64
_MAX_MESSAGE = 200  # the longest thing a machine says on its control link is far shorter


class Directory:
    """Who may link: proof -> link id. ``NOT_NEEDED`` for a machine with an ordinary address."""

    NOT_NEEDED = ""

    def __init__(self, machines: Path, queue: EnrollQueue) -> None:
        self._machines, self._queue = machines, queue
        self._read_at: tuple | None = None
        self._ids: dict[bytes, str] = {}
        self._error: OSError | MachineSourceError | None = None

    def _state(self) -> tuple:
        """Changes whenever the key store or the queue does (both are written by a rename), and every
        minute, because a registration also expires."""
        marks: list = [int(time.time() // 60)]
        for path in (self._machines, self._queue.pending_dir):
            try:
                stat = path.stat()
                marks.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
            except FileNotFoundError:
                marks.append(None)
        return tuple(marks)

    def _known(self) -> dict[str, str]:
        ids: dict[str, str] = {}
        entries = load_keystore(self._machines, missing_ok=True).values()
        for entry in entries:
            ids[client_proof(entry.key)] = link_id_of(entry.url) or self.NOT_NEEDED
        for pending in self._queue.pending():
            proof = client_proof(pending.registration.key)
            if not ids.get(proof):  # an ordinary machine that registered again may be moving to client mode
                ids[proof] = pending.id
        return ids

    def lookup(self, proof: str) -> str | None:
        """Asked for every attempt, also a stranger's, and on every connection: a removed machine loses its
        link at once. So the files are read only after a change: reading them for each attempt would let
        anyone stall the process that carries all links. By hash, so the time taken tells nothing."""
        state = self._state()
        if state != self._read_at:
            self._error = None
            try:
                self._ids = {hashlib.sha256(known.encode()).digest(): link_id
                             for known, link_id in self._known().items()}
            except (OSError, MachineSourceError) as exc:  # remembered too, or each attempt reads again
                logger.error("client: the key store or the queue cannot be read (%s)", type(exc).__name__)
                self._error = exc
            self._read_at = state
        if self._error is not None:
            raise self._error
        return self._ids.get(hashlib.sha256(proof.encode("utf-8", "replace")).digest())


class _Link:
    def __init__(self, link_id: str, proof: str, control: WebSocket) -> None:
        self.id, self.proof, self.control = link_id, proof, control
        self.server: asyncio.AbstractServer | None = None
        self.waiting: dict[str, asyncio.Future[tuple[WebSocket, asyncio.Event]]] = {}
        self.streams: set[asyncio.Task] = set()


class ClientHub:
    """At most one link per client-mode machine and waiting registration, so their number is bounded."""

    def __init__(self, directory: Directory, address_of: Callable[[HTTPConnection], str],
                 allow_refused: Callable[[str], bool], allow_link: Callable[[str], bool]) -> None:
        self._directory, self._address_of = directory, address_of
        self._allow_refused, self._allow_link = allow_refused, allow_link
        self._links: dict[str, _Link] = {}
        self._ending: set[asyncio.Task] = set()  # a stream cannot wait for the end of its own link

    def routes(self) -> list[WebSocketRoute]:
        return [WebSocketRoute(CONTROL_PATH, self._control), WebSocketRoute(DATA_PATH, self._data)]

    async def _identify(self, socket: WebSocket) -> tuple[str, str] | None:
        """``(link id, proof)``, or None after the refusal was sent. Only refusals count for the limit,
        so a stranger at the same public address cannot lock a real machine out."""
        address, proof = self._address_of(socket), socket.headers.get(PROOF_HEADER, "")
        try:
            link_id = self._directory.lookup(proof)
        except (OSError, MachineSourceError):
            await _refuse(socket, 503, "not available")
            return None
        if link_id:
            return link_id, proof
        if link_id == Directory.NOT_NEEDED:
            await _refuse(socket, REFUSED_NOT_NEEDED, "not needed")
        elif self._allow_refused(source_group(address)):
            logger.warning("client: a link from %s refused: unknown key", address)
            await _refuse(socket, REFUSED_UNKNOWN, "unknown")
        else:
            await _refuse(socket, 429, "too many requests")
        return None

    # -- the control link --------------------------------------------------------------------

    async def _control(self, socket: WebSocket) -> None:
        identity = await self._identify(socket)
        if identity is None:
            return
        if not self._allow_link(identity[0]):
            await _refuse(socket, 429, "too many requests")
            return
        await socket.accept()
        link = _Link(*identity, socket)
        old = self._links.get(link.id)
        self._links[link.id] = link
        if old is not None:
            await self._end(old, "a newer link took over")
        try:
            await self._open_socket(link)
            logger.info("client: %s linked from %s", link.id, self._address_of(socket))
            while (message := await asyncio.wait_for(socket.receive(), SILENT_S))["type"] != "websocket.disconnect":
                self._machine_says(link, message.get("text"))
                if not self._still_known(link):
                    await self._end(link, "it is no client-mode machine any more", cut=True)
                    return
        except asyncio.TimeoutError:
            await self._end(link, "it is silent", cut=True)
        except OSError as exc:
            logger.error("client: %s: its socket cannot be made (%s: %s)", link.id, type(exc).__name__, exc)
        finally:
            await self._end(link, "the machine disconnected")

    def _still_known(self, link: _Link) -> bool:
        """Checked with everything the machine says, so every few seconds: a rejected or expired
        registration does not stay linked."""
        try:
            return self._directory.lookup(link.proof) == link.id
        except (OSError, MachineSourceError):
            return True  # unreadable now is no proof; a new connection is refused meanwhile

    def _machine_says(self, link: _Link, text: str | None) -> None:
        """``{"failed": <id>}``: it could not make that connection. Anything else only shows it is there."""
        if text is None or len(text) > _MAX_MESSAGE:
            return
        try:
            answer = link.waiting.get(json.loads(text)["failed"])
        except (ValueError, KeyError, TypeError, RecursionError):
            return
        if answer is not None and not answer.done():
            answer.set_exception(ConnectionRefusedError("the agent could not make the connection"))

    async def _open_socket(self, link: _Link) -> None:
        folder = client_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        path = socket_path(link.id)
        path.unlink(missing_ok=True)

        def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.ensure_future(self._stream(link, reader, writer))
            link.streams.add(task)
            task.add_done_callback(link.streams.discard)

        server = await asyncio.start_unix_server(connected, path=str(path))
        if self._links.get(link.id) is not link:  # replaced meanwhile
            server.close()
            return
        link.server = server
        path.chmod(0o600)

    def _end_soon(self, link: _Link, why: str, *, cut: bool = False) -> None:
        task = asyncio.ensure_future(self._end(link, why, cut=cut))
        self._ending.add(task)
        task.add_done_callback(self._ending.discard)

    async def _end(self, link: _Link, why: str, *, cut: bool = False) -> None:
        """No new connection through *link*. The open ones go on (a long tool call may still be running,
        on its own connection) unless *cut*: the machine is gone, or lost its place in the fleet."""
        if self._links.get(link.id) is link:
            del self._links[link.id]
            socket_path(link.id).unlink(missing_ok=True)
            logger.info("client: %s unlinked: %s", link.id, why)
        if link.server is not None:
            link.server.close()
            link.server = None
        if cut:
            for task in list(link.streams):
                task.cancel()
        with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):  # it may be gone already
            await link.control.close()

    # -- one connection ----------------------------------------------------------------------

    async def _stream(self, link: _Link, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        open_id = secrets.token_hex(16)
        answer: asyncio.Future[tuple[WebSocket, asyncio.Event]] = asyncio.get_running_loop().create_future()
        finished: asyncio.Event | None = None
        try:
            if len(link.streams) > MAX_STREAMS_PER_LINK:
                logger.warning("client: %s has %d connections, one more was refused", link.id, MAX_STREAMS_PER_LINK)
                return
            if self._directory.lookup(link.proof) != link.id:
                self._end_soon(link, "it is no client-mode machine any more", cut=True)
                return
            link.waiting[open_id] = answer
            await link.control.send_json({"open": open_id})
            data, finished = await asyncio.wait_for(answer, ANSWER_S)
            await _join(data, reader, writer)
        except asyncio.TimeoutError:
            # The link stays: one lost connection is no proof, and a dead machine is found by its silence
            logger.warning("client: %s did not open a connection in %d s", link.id, ANSWER_S)
        except (OSError, MachineSourceError, RuntimeError, WebSocketDisconnect) as exc:
            logger.info("client: a connection to %s ended (%s)", link.id, type(exc).__name__)
        finally:
            link.waiting.pop(open_id, None)
            if finished is not None:
                finished.set()
            writer.close()

    async def _data(self, socket: WebSocket) -> None:
        identity = await self._identify(socket)
        if identity is None:
            return
        link = self._links.get(identity[0])
        answer = link.waiting.pop(socket.headers.get(OPEN_HEADER, ""), None) if link is not None else None
        if answer is None or answer.done():
            await _refuse(socket, 404, "nothing waits for this connection")
            return
        await socket.accept()
        finished = asyncio.Event()
        if answer.done():  # it gave up during the accept
            await socket.close()
            return
        answer.set_result((socket, finished))
        await finished.wait()
        with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):
            await socket.close()


async def _refuse(socket: WebSocket, status: int, text: str) -> None:
    await socket.send_denial_response(PlainTextResponse(text + "\n", status_code=status))


async def _heard(data: WebSocket) -> dict:
    """The next message. Only the wait for the machine is limited, never the write to a slow consumer."""
    try:
        return await asyncio.wait_for(data.receive(), SILENT_S)
    except asyncio.TimeoutError:
        raise ConnectionResetError("the machine is silent") from None


async def _join(data: WebSocket, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Carry bytes both ways until either side ends. What the machine sent before it closed is written."""

    async def to_machine() -> None:
        while chunk := await reader.read(_CHUNK):
            await data.send_bytes(chunk)

    async def from_machine() -> None:
        while (message := await _heard(data))["type"] == "websocket.receive":
            if chunk := message.get("bytes"):
                writer.write(chunk)
                await writer.drain()

    tasks = [asyncio.ensure_future(to_machine()), asyncio.ensure_future(from_machine())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
