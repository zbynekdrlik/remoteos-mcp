"""Send every reply in small pieces (#202).

A tool reply is one server-sent event, handed to uvicorn as one body message and, on Windows, to the
kernel as one send: the whole reply then sits in non-paged memory until it is acknowledged. Giving
several MB back at once kept an audio PC from serving its network card for up to 4 ms, a hole in the
Dante audio. In pieces, uvicorn waits before each one until the transport has drained (its high-water
mark is 64 KB), so the socket never holds more than about 256 KB.
"""

from __future__ import annotations

PIECE_BYTES = 64 * 1024


class PacedReplyMiddleware:
    """Must be the outermost middleware: its ``send`` is then uvicorn's own, the one that waits."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def paced(message) -> None:
            body = message.get("body", b"")
            if message["type"] != "http.response.body" or len(body) <= PIECE_BYTES:
                await send(message)
                return
            more = message.get("more_body", False)
            for start in range(0, len(body), PIECE_BYTES):
                end = start + PIECE_BYTES
                await send({**message, "body": body[start:end], "more_body": more or end < len(body)})

        await self.app(scope, receive, paced)
