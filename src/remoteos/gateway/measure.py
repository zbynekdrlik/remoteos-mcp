"""Measurement windows and the call counter in the running gateway (#151, airuleset#1419).

**Flag only.** A window never refuses, delays or changes a call, and there is no switch for that:
refusing needs the owner's direct OK first.

**The flag.** Every request the gateway sends on to a box is compared with the open windows. A call
is flagged when ANOTHER account holds the machine's box:

- ``foreign``  — the consumer belongs to a different account on this host;
- ``unmapped`` — the consumer has no account here, so it is never treated as the window's owner.

A consumer's account is the ``account`` of its project in ``projects.toml``: the unix account its
sessions run as, which is also the account's folder name in the registry. Only a consumer that
``sync-configs`` manages, of a project on THIS host, has one; the same account name on another host
is another account. **Limit:** projects that share an account cannot be told apart, so a call from
the window's own account is never flagged, even when another project makes it.

**The counter.** ``<root>/<our account>/mcp-calls.json``, for airuleset's preflight::

    {"updated": <epoch>, "period_s": 60, "boxes": {"<box>": <requests active in the last 60 s>}}

- Every HTTP request sent on to the box counts, not only ``tools/call``: preflight asks about load.
  The one retry is the same call. A refused request never counts. A failed connection does: too
  high is the safe direction.
- A POST counts from the moment it is sent until a period after it ENDS, however long it runs. Any
  other method counts only when it starts: the GET stream sits idle on the box for minutes.
- Only a box that matches exactly one machine, and that machine only it, is in the file (0 = no
  calls). Any other box is left out: missing means unknown.
- Counting uses the monotonic clock, so a clock jump changes nothing. Only ``updated`` (and a
  window's ``until``) is wall-clock time.
- The file never claims more history than this process has. An old one is deleted at the start (it
  would still look fresh), the first one is written after a whole period, and a clean stop deletes it.

One task reads the registry and the manifest, and another writes the counter. All file work happens
in threads, and a call only looks at memory. Calls that do not go through this process are not
seen: direct entries, SSH, and the probes of ``remoteos-gateway check`` and the other commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol

from remoteos.gateway.fileops import atomic_write
from remoteos.gateway.manifest import ManifestError, load_manifest
from remoteos.gateway.measure_registry import (
    MeasureRegistry,
    ProblemLog,
    current_account,
    machine_host,
    match_boxes,
    read_registry,
)
from remoteos.gateway.registry import SYNC_MANAGER, LiveConfig, Registry, file_signature

logger = logging.getLogger("remoteos.gateway.measure")

COUNTER_NAME = "mcp-calls.json"
COUNTER_MODE = 0o644  # preflight reads it from every account; it holds only box names, counts and times
PERIOD_S = 60  # preflight's own default; it treats a file older than two periods as unknown
WRITE_S = 10.0
REFRESH_S = 5.0

FOREIGN = "foreign"
UNMAPPED = "unmapped"


class Clock(Protocol):
    """The ``time`` module, or a test's clock."""

    def time(self) -> float: ...

    def monotonic(self) -> float: ...


def _nothing() -> None:
    return None


class CallCounter:
    """Requests per machine address: those running, and when the others ended. Used only on the event loop."""

    def __init__(self, period_s: float, monotonic: Callable[[], float]) -> None:
        self._period_s = period_s
        self._monotonic = monotonic
        self._running: dict[str, int] = {}
        self._ended: dict[str, deque[float]] = {}

    def touch(self, host: str) -> None:
        """A request that counts only when it starts."""
        ended = self._ended.setdefault(host, deque())
        ended.append(self._monotonic())
        self._drop_old(ended)

    def begin(self, host: str) -> Callable[[], None]:
        """A request that counts while it runs. Returns what ends it (calling it again does nothing)."""
        self._running[host] = self._running.get(host, 0) + 1
        ended = False

        def end() -> None:
            nonlocal ended
            if ended:
                return
            ended = True
            self._running[host] -= 1
            if not self._running[host]:
                del self._running[host]
            self.touch(host)

        return end

    def count(self, hosts: Iterable[str]) -> int:
        """The requests active at any moment of the last period, at all of *hosts* together."""
        self.prune()
        return sum(self._running.get(host, 0) + len(self._ended.get(host, ())) for host in hosts)

    def prune(self) -> None:
        for ended in self._ended.values():
            self._drop_old(ended)
        self._ended = {host: ended for host, ended in self._ended.items() if ended}

    def size(self) -> int:
        return sum(map(len, self._ended.values()))

    def _drop_old(self, ended: deque[float]) -> None:
        oldest = self._monotonic() - self._period_s
        while ended and ended[0] < oldest:
            ended.popleft()


class Measurement:
    """What the gateway knows about measurement windows, and its call counter."""

    def __init__(
        self,
        config: LiveConfig,
        root: Path,
        *,
        manifest_path: Path,
        local_host: str,
        clock: Clock = time,
        period_s: int = PERIOD_S,
        write_s: float = WRITE_S,
        refresh_s: float = REFRESH_S,
    ) -> None:
        self.registry = MeasureRegistry()
        self._config = config
        self._root = Path(root)
        self._manifest_path = Path(manifest_path)
        self._local_host = local_host
        self._clock = clock
        self._period_s = period_s
        self._write_s = write_s
        self._refresh_s = refresh_s
        self._problems = ProblemLog(logger, clock.monotonic)
        self._counter = CallCounter(period_s, clock.monotonic)
        self._started = clock.monotonic()
        account = current_account()
        self._file = self._root / account / COUNTER_NAME if account else None
        self._file_lock = threading.Lock()
        self._closed = False
        self._accounts: dict[str, str] = {}  # consumer -> account, from the manifest
        self._manifest_signature: object = object()  # never equal to a real one: the first read loads it

    # -- per call: memory only, and never an error for the caller ------------------------------

    def contact(
        self, consumer: str | None, registry: Registry, url: str, *, running: bool
    ) -> tuple[list[dict[str, str]], Callable[[], None]]:
        """A request is about to be sent to the box at *url*: count it, and return its flags and
        what ends it. *running* = it counts while it runs."""
        flags: list[dict[str, str]] = []
        end = _nothing
        try:
            host = machine_host(url)
            if host is not None:
                if running:
                    end = self._counter.begin(host)
                else:
                    self._counter.touch(host)
                flags = self._flags(consumer, registry, host)
        except Exception as exc:  # this only watches: the call goes on
            self._problems.report("gateway", "a call", f"not checked ({type(exc).__name__})", logging.ERROR)
        return flags, end

    def account_of(self, consumer: str | None, registry: Registry) -> str | None:
        """The account *consumer* runs as on this host, or None. Never derived from a name: a hand-made
        consumer that is called like a project's is not that project."""
        known = registry.consumers.get(consumer) if consumer is not None else None
        if known is None or known.managed_by != SYNC_MANAGER:
            return None
        return self._accounts.get(consumer)

    def _flags(self, consumer: str | None, registry: Registry, host: str) -> list[dict[str, str]]:
        holders = self.registry.holders(host, self._clock.time())
        if not holders:
            return []
        account = self.account_of(consumer, registry)
        kind = UNMAPPED if account is None else FOREIGN
        return [
            {"box": window.box, "account": holder, "kind": kind}
            for holder, window in sorted(holders.items())
            if holder != account
        ]

    # -- the registry and the manifest ---------------------------------------------------------

    async def refresh(self) -> None:
        """Read the registry and the manifest, in a thread: the event loop never waits for a file."""
        self.registry = await asyncio.to_thread(self._read)

    def _read(self) -> MeasureRegistry:
        self._read_manifest()
        return read_registry(self._root, self._problems)

    def _read_manifest(self) -> None:
        """A deleted manifest maps nobody. A broken one keeps the last good mapping, like the gateway's other files."""
        try:
            signature = file_signature(self._manifest_path)
            if signature == self._manifest_signature:
                return
            projects = load_manifest(self._manifest_path).projects.values() if signature else ()
        except (ManifestError, OSError, RecursionError) as exc:
            # the type only: the manifest's error texts repeat values
            self._problems.report(
                "gateway",
                self._manifest_path.name,
                f"cannot be used ({type(exc).__name__}): the consumers' accounts"
                " stay as they were; `remoteos-gateway sync-configs --dry-run` says why",
            )
            return
        self._accounts = {p.consumer: p.account for p in projects if p.host == self._local_host}
        self._manifest_signature = signature
        logger.info("measurement windows: %d consumer(s) have an account on %s", len(self._accounts), self._local_host)

    # -- the counter file ----------------------------------------------------------------------

    async def write(self) -> None:
        """Write the counter as it is now, once this process has a whole period of history."""
        if self._clock.monotonic() - self._started < self._period_s:
            return
        urls = {name: upstream.url for name, upstream in self._config.snapshot()[1].items()}
        registry = self.registry
        matched = await asyncio.to_thread(match_boxes, registry, urls, self._problems)
        data = {
            "updated": self._clock.time(),
            "period_s": self._period_s,
            "boxes": {box: self._counter.count(registry.boxes[box]) for box in sorted(matched)},
        }
        await asyncio.to_thread(self._write_file, (json.dumps(data) + "\n").encode("utf-8"))

    def _write_file(self, data: bytes) -> None:
        with self._file_lock:
            if self._closed:
                return
            try:
                if self._file is None:
                    raise OSError("this process has no account name")
                if not self._file.parent.is_dir():  # atomic_write would create it; airuleset owns these folders
                    raise FileNotFoundError(None, "its folder does not exist")
                atomic_write(str(self._file), data, mode=COUNTER_MODE)
            except OSError as exc:
                reason = exc.strerror or str(exc)
                self._problems.report("gateway", "the call counter", f"cannot be written ({reason})")

    def _remove_file(self, *, close: bool = False) -> None:
        with self._file_lock:
            self._closed = close
            if self._file is None:
                return
            try:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self._file)
            except OSError as exc:
                self._problems.report(
                    "gateway", "the old call counter", f"cannot be deleted ({exc.strerror})", logging.ERROR
                )

    # -- running -------------------------------------------------------------------------------

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        """Run both tasks. The stop waits for a write in progress, so it cannot bring the file back."""
        self._started = self._clock.monotonic()
        await asyncio.to_thread(self._remove_file)
        await self._guarded(self.refresh)  # the first call is checked too
        stop = asyncio.Event()
        tasks = [
            asyncio.create_task(self._every(self._refresh_s, self.refresh, stop)),
            asyncio.create_task(self._every(self._write_s, self.write, stop)),
        ]
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(*tasks)
            await asyncio.to_thread(self._remove_file, close=True)

    async def _every(self, seconds: float, step: Callable[[], Awaitable[None]], stop: asyncio.Event) -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), seconds)
            if stop.is_set():
                return
            await self._guarded(step)

    async def _guarded(self, step: Callable[[], Awaitable[None]]) -> None:
        try:
            await step()
        except Exception as exc:  # an unattended task: one bad round never ends it
            self._problems.report("gateway", "a round", f"failed ({type(exc).__name__}), trying again", logging.ERROR)
