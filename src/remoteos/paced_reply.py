"""Send every reply in small pieces (#202).

A tool reply is one server-sent event, handed to uvicorn as one body message and, on Windows, to the
kernel as one send: the whole reply then sits in non-paged memory until it is acknowledged. Giving
several MB back at once kept an audio PC from serving its network card for up to 4 ms, a hole in the
Dante audio. In pieces, uvicorn waits before each one until the transport has drained, so over plain
HTTP no write is larger than a piece and asyncio holds two of them at most. What the kernel buffers
on top is its own setting. (TLS writes up to about 512 KB at once; no machine of ours serves TLS.)
"""

from __future__ import annotations

import asyncio

PIECE_BYTES = 64 * 1024


class PacedReplyMiddleware:
    """The first of our middleware, so that it sees every reply, also a refusal of the others."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # sse-starlette pings from another task: a message must stay whole, as it was in one write
        whole = asyncio.Lock()

        async def paced(message) -> None:
            body = message.get("body", b"")
            async with whole:
                if message["type"] != "http.response.body" or len(body) <= PIECE_BYTES:
                    await send(message)
                    return
                more = message.get("more_body", False)
                for start in range(0, len(body), PIECE_BYTES):
                    end = start + PIECE_BYTES
                    await send({**message, "body": body[start:end], "more_body": more or end < len(body)})

        await self.app(scope, receive, paced)
