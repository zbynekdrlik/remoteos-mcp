"""File work that may hang, without ever holding up this process (#151).

``asyncio.to_thread`` is not enough. Cancelling it leaves its thread running, and Python waits for
the executor's threads when it exits. Each call here gets a daemon thread of its own, so a call that
never returns delays neither its caller beyond the limit nor the end of the process. The thread itself
cannot be stopped, so a caller must not start another one while its last one is still busy.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from collections.abc import Callable
from typing import Any


def _start(function: Callable[..., Any], *args: Any) -> concurrent.futures.Future:
    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_running_or_notify_cancel()  # from here on a caller that gives up cannot cancel it

    def run() -> None:
        try:
            result = function(*args)
        except BaseException as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)

    threading.Thread(target=run, name=f"bounded-{function.__name__}", daemon=True).start()
    return future


def call_within(seconds: float, function: Callable[..., Any], *args: Any) -> Any:
    """The result of *function*, or ``TimeoutError`` after *seconds*."""
    return _start(function, *args).result(timeout=seconds)


async def in_daemon_thread(function: Callable[..., Any], *args: Any) -> Any:
    """Like ``asyncio.to_thread``, but the thread never delays the end of the process."""
    return await asyncio.wrap_future(_start(function, *args))
