"""A reply leaves in small pieces, whatever its size (#202).

Windows keeps everything handed to a socket in one write in the kernel's non-paged memory until it
is acknowledged. On an audio PC giving back several MB at once stopped the Dante reception for up to
4 ms, so the server must never have more than a little with the socket.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
import time

import pytest
from click.testing import CliRunner
from fleet_harness import LoopbackServer

from remoteos import __main__ as cli_main
from remoteos import cli_call

MAX_OUTSTANDING = 256 * 1024
BIG = bytes(range(256)) * 4 * 8 * 1024  # 8 MiB


async def _big_reply(scope, receive, send):
    """What the MCP SDK does with a tool reply: the whole event is ONE body message."""
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
    await send({"type": "http.response.body", "body": BIG, "more_body": True})
    await send({"type": "http.response.body", "body": b"", "more_body": False})


def _served(monkeypatch, *args):
    """The keyword arguments the real start-up hands to FastMCP's ``mcp.run``."""
    seen: dict = {}
    monkeypatch.setattr(cli_main.mcp, "run", lambda **kwargs: seen.update(kwargs))
    monkeypatch.setattr(cli_main, "_apply_tool_filter", lambda enabled: None)  # it edits the shared server
    result = CliRunner().invoke(cli_main.cli, list(args), catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return seen


def test_the_start_never_asks_the_internet_for_a_newer_fastmcp(monkeypatch):
    """FastMCP does that inside its banner, before the server listens: on a slow or closed network the
    start waited for it (#230)."""
    assert _served(monkeypatch, "--host", "127.0.0.1")["show_banner"] is False


def _wrap(app, middleware):
    for item in reversed(middleware):
        app = item.cls(app, *item.args, **item.kwargs)
    return app


@pytest.fixture
def transport_writes(monkeypatch):
    """(size of the write, bytes still in the transport after it) of every server write."""
    from asyncio import proactor_events, selector_events

    seen: list[tuple[int, int]] = []
    for cls in (selector_events._SelectorSocketTransport, proactor_events._ProactorBaseWritePipeTransport):
        real = cls.write

        def write(self, data, _real=real):
            _real(self, data)
            seen.append((len(data), self.get_write_buffer_size()))

        monkeypatch.setattr(cls, "write", write)
    return seen


def test_a_big_reply_never_piles_up_at_the_socket(monkeypatch, transport_writes):
    """The start-up's own middleware on a real uvicorn, read by a client that starts late."""
    middleware = _served(monkeypatch, "--host", "127.0.0.1").get("middleware", [])
    with LoopbackServer(_wrap(_big_reply, middleware)) as server:
        with socket.create_connection(("127.0.0.1", server.port), timeout=30) as client:
            client.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
            time.sleep(0.5)  # the server has sent all it is willing to send without an acknowledgement
            got = b""
            chunks = []
            while piece := client.recv(1 << 20):
                chunks.append(piece)
            got = b"".join(chunks)
    head, _, body = got.partition(b"\r\n\r\n")
    assert b" 200 " in head.split(b"\r\n")[0]
    assert hashlib.sha256(body).digest() == hashlib.sha256(BIG).digest()
    assert max(size for size, _left in transport_writes) <= MAX_OUTSTANDING // 2
    assert max(left for _size, left in transport_writes) <= MAX_OUTSTANDING


@pytest.mark.parametrize("args", [(), ("--auth-key", "k", "--ip-allowlist", "127.0.0.1")])
def test_the_server_paces_outside_every_other_middleware(monkeypatch, args):
    from remoteos.paced_reply import PacedReplyMiddleware

    middleware = _served(monkeypatch, "--host", "127.0.0.1", *args)["middleware"]
    assert middleware[0].cls is PacedReplyMiddleware


def _messages(*bodies):
    from remoteos.paced_reply import PacedReplyMiddleware

    async def app(scope, receive, send):
        for message in bodies:
            await send(message)

    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(PacedReplyMiddleware(app)({"type": "http"}, None, send))
    return sent


def test_the_pieces_keep_the_bytes_and_only_the_last_one_ends_the_reply():
    from remoteos.paced_reply import PIECE_BYTES

    body = BIG[: 3 * PIECE_BYTES + 1]
    sent = _messages({"type": "http.response.body", "body": body, "more_body": False})
    assert [len(m["body"]) for m in sent] == [PIECE_BYTES] * 3 + [1]
    assert b"".join(m["body"] for m in sent) == body
    assert [m["more_body"] for m in sent] == [True, True, True, False]


def test_a_streamed_event_stays_open_after_its_pieces():
    from remoteos.paced_reply import PIECE_BYTES

    sent = _messages({"type": "http.response.body", "body": BIG[: 2 * PIECE_BYTES], "more_body": True})
    assert [m["more_body"] for m in sent] == [True, True]


def test_small_messages_pass_unchanged():
    messages = [
        {"type": "http.response.start", "status": 200, "headers": []},
        {"type": "http.response.body", "body": b"ok", "more_body": True},
        {"type": "http.response.body"},
    ]
    assert _messages(*messages) == messages


def test_get_asks_for_at_most_one_megabyte_at_a_time():
    """Measured harmless on the audio PC: 0 stalls in 14 reads."""
    assert cli_call.GET_CHUNK_BYTES <= 1_000_000


def test_a_ping_from_another_task_never_lands_inside_a_reply():
    """sse-starlette pings from its own task, without a lock: inside an event it is broken JSON."""
    from remoteos.paced_reply import PIECE_BYTES, PacedReplyMiddleware

    reply, ping = b"r" * (3 * PIECE_BYTES), b": ping\r\n\r\n"

    async def app(scope, receive, send):
        async with asyncio.TaskGroup() as tasks:
            for body in (reply, ping):
                tasks.create_task(send({"type": "http.response.body", "body": body, "more_body": True}))

    sent = []

    async def send(message):
        await asyncio.sleep(0)  # the socket drains: the other task gets its turn
        sent.append(message["body"])

    asyncio.run(PacedReplyMiddleware(app)({"type": "http"}, None, send))
    assert b"".join(sent) == reply + ping
