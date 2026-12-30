"""The rig lease in the running gateway (#165): who holds a broadcast box right now.

The projects that work on the broadcast rig reserve its boxes (the lease of dcontroller, one public
JSON document). While ANOTHER project holds a box, the gateway refuses a tool call to it (owner
22.12.2026); ``Gateway.rig_lease_refusal`` is the one place that does. This module reads the lease and
answers one question, :meth:`RigLease.held_against`.

- **Configured** by ``[rig_lease]`` of ``projects.toml`` (``manifest.RigLeaseTable``): the url, and
  which machine each of the lease's resources is. No table = off, and nothing is read.
- **Read in the background**, every ``REFRESH_S``. A call only looks at memory, so a lease server that
  hangs holds up no call. A refusal can start and end one round late.
- **Unknown = the call passes.** The gateway is the emergency access too, so a dead lease server must
  never lock the boxes. An error status or an answer that is not a lease is unknown at once. A read
  that gets no answer keeps the last one, for ``STALE_S`` from the start of the read that brought it.
- **The box's own entry decides** (``resources.<name>``), never the top-level ``holder``: several
  projects can hold different boxes. ``stale: true`` = its holder is dead = free. ``held`` with no
  readable repo = held by nobody we know, so everybody is refused.
- **A gentle copy passes** (#212): one small ranged read of a file (:func:`copy_size`), one at a time
  per box (:meth:`RigLease.copy_turn`) and paced to ``copy_mb_per_s``, unless the holder's entry says
  ``no_copies: true``. The gateway keeps the pace, so no client can ignore it.
- **Whose lease it is:** the consumer's project (``projects.toml``, only a consumer that ``sync-configs``
  manages) against the last part of the holder's ``repo``.

Everything in the answer is another service's text: only checked or cleaned values leave this module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx2

from remoteos.gateway.bounded import in_daemon_thread
from remoteos.gateway.manifest import Manifest, ManifestError, ManifestFile, RigLeaseTable
from remoteos.gateway.registry import SYNC_MANAGER, Registry
from remoteos.gateway.rig_override import clean

logger = logging.getLogger("remoteos.gateway.rig_lease")

REFRESH_S = 3.0
READ_S = 2.0  # one whole read, however slowly the bytes come
STALE_S = 30.0  # without a good read for this long, the lease is unknown
MAX_ANSWER_BYTES = 256 * 1024
_JOB_CHARS = 120

# The calls of `remoteos-call get`, and the most bytes one of them may read (#212)
COPY_CALLS = {"FileDownload": 1_000_000, "FileHash": 16 * 1024 * 1024}
# A turn ends when its call ends. A client that stops reading, or a box that hangs, ends no call.
COPY_TURN_S = 300.0

_REPO_RE = re.compile(r"(?:[A-Za-z0-9._-]{1,100}/)?[A-Za-z0-9._-]{1,100}")
_TIME_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)


def copy_size(tool: object, arguments: object) -> int | None:
    """The bytes a gentle copy call reads, or None: any other call, also the same tool without a small
    ``length``. An agent that knows no ranges refuses the arguments and reads nothing."""
    limit = COPY_CALLS.get(tool) if isinstance(tool, str) else None
    length = arguments.get("length") if isinstance(arguments, dict) else None
    if limit is None or type(length) is not int or not 1 <= length <= limit:
        return None
    return length


class BadAnswer(Exception):
    """The lease server answered, but not with a lease. A fixed text, never a value from the answer."""


@dataclass(frozen=True)
class Hold:
    """One box that somebody holds."""

    resource: str
    repo: str | None  # None: held, but by nobody we can name
    job: str | None = None
    until: str | None = None  # the holder's own estimate, UTC
    no_copies: bool = False  # the holder forbids gentle copies too (#212)

    @property
    def holder(self) -> str:
        return self.repo or "unknown"

    def belongs_to(self, names: Iterable[str]) -> bool:
        """*names*: every name of the asking project, none for a caller that is no project."""
        return self.repo is not None and self.repo.rsplit("/", 1)[-1].casefold() in {name.casefold() for name in names}

    def refusal(self, copies_on: bool) -> str:
        """What the caller reads instead of the tool's result. *copies_on*: the gateway lets copies through."""
        job = f' (job "{self.job}")' if self.job else ""
        until = f"expected release {self.until}" if self.until else "no release time given"
        if self.no_copies:
            copies = " The holder also forbids copying files from it meanwhile."
        elif copies_on:
            copies = (
                " Meanwhile only `remoteos-call <machine> get <remote> <local>` passes, slowly, and only when"
                " the box's agent is 0.7.0.dev98 or newer."
            )
        else:
            copies = " Copying files from a reserved box is switched off on this gateway."
        return (
            f"Refused, the tool did not run: the rig box {self.resource} is reserved by {self.holder}{job}, {until}."
            f"{copies}"
            " Wait until it is released. Only in an emergency, override it for this one call and say why:"
            " `override_rig_lease` of the fleet server's Call, or"
            ' `remoteos-call --override-rig-lease "<reason>" ...`.'
        )


def read_answer(body: bytes, resources: Iterable[str]) -> tuple[dict[str, Hold], frozenset[str]]:
    """``(what is held, what is unknown)`` of *resources*. A bad entry costs only its own box."""
    try:
        document = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise BadAnswer("the answer is not JSON") from exc
    entries = document.get("resources") if isinstance(document, dict) else None
    if not isinstance(entries, dict):  # also dcontroller's own degraded answer
        raise BadAnswer("the answer lists no resources")
    held: dict[str, Hold] = {}
    unknown = set()
    for resource in resources:
        entry = entries.get(resource)
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("held"), bool)
            or not isinstance(entry.get("stale"), (bool, type(None)))
        ):
            unknown.add(resource)
        elif entry["held"] and entry["stale"] is not True:
            held[resource] = _hold(resource, entry)
    return held, frozenset(unknown)


def _hold(resource: str, entry: dict) -> Hold:
    who = entry.get("holder")
    repo, job = (who.get("repo"), who.get("job")) if isinstance(who, dict) else (None, None)
    until = entry.get("expected_release_at")
    return Hold(
        resource=resource,
        repo=repo if isinstance(repo, str) and _REPO_RE.fullmatch(repo) else None,
        job=clean(job, _JOB_CHARS) or None if isinstance(job, str) else None,
        until=until if isinstance(until, str) and _TIME_RE.fullmatch(until) else None,
        no_copies=entry.get("no_copies") is True,
    )


class _CopyLane:
    """The gentle copies from one box: one at a time, each after the pause the one before it earned."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.free_at = 0.0


class RigLease:
    def __init__(
        self,
        manifest_path: Path,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        refresh_s: float = REFRESH_S,
    ) -> None:
        self._manifest = ManifestFile(manifest_path)
        self._manifest_ok = True
        self._manifest_read: asyncio.Task | None = None  # one that still hangs
        self._stopping = False
        self._monotonic = monotonic
        self._refresh_s = refresh_s
        self._table: RigLeaseTable | None = None
        self._projects: dict[str, tuple[str, ...]] = {}  # consumer -> its project's names
        self._held: dict[str, Hold] = {}  # resource -> its holder, from the last good read
        self._read_at: float | None = None  # when that read began; None = unknown
        self._copies: dict[str, _CopyLane] = {}  # machine -> its lane
        # what the log said last, so it speaks once per change
        self._said_known: bool | None = None
        self._said_unknown: frozenset[str] = frozenset()
        self._said_held: dict[str, str] = {}
        # The bare transport: a client logs every request at INFO, here one line every 3 s for good. It
        # also has no redirects, cookies or proxies from the environment. No connection is kept.
        self._transport = httpx2.AsyncHTTPTransport(trust_env=False, limits=httpx2.Limits(max_keepalive_connections=0))

    # -- per call: memory only -----------------------------------------------------------------

    def held_against(self, consumer: str | None, registry: Registry, machine: str) -> Hold | None:
        """The hold of ANOTHER project on *machine*, or None: free, *consumer*'s own, no rig box, unknown."""
        if self._table is None or not self._known():
            return None
        names = self._names_of(consumer, registry)
        for resource, name in self._table.machines.items():
            hold = self._held.get(resource) if name == machine else None
            if hold is not None and not hold.belongs_to(names):
                return hold
        return None

    def refusal(self, hold: Hold) -> str:
        return hold.refusal(self._copy_pace() > 0)

    def lets_copy(self, hold: Hold) -> bool:
        return self._copy_pace() > 0 and not hold.no_copies

    def _copy_pace(self) -> float:
        return self._table.copy_mb_per_s * 1e6 if self._table is not None else 0.0

    async def copy_turn(self, machine: str, size: int) -> Callable[[], None]:
        """Wait until *machine* may send *size* bytes of a gentle copy. The result ends the turn: call it
        when the call is over, any number of times. The pause counts from the start of the call, so a
        call that is cut off has paid for what the box still reads."""
        lane = self._copies.setdefault(machine, _CopyLane())
        await lane.lock.acquire()
        try:
            await asyncio.sleep(max(0.0, lane.free_at - time.monotonic()))
        except BaseException:
            lane.lock.release()
            raise
        pace = self._copy_pace()  # 0: switched off meanwhile, and the caller asks again
        lane.free_at = time.monotonic() + (size / pace if pace else 0.0)
        ended = False

        def end() -> None:
            nonlocal ended
            if not ended:
                ended = True
                limit.cancel()
                lane.lock.release()

        def cut() -> None:
            logger.warning("rig lease: a copy call to %s runs over %d s, the next may start", machine, COPY_TURN_S)
            end()

        limit = asyncio.get_running_loop().call_later(COPY_TURN_S, cut)
        return end

    def _known(self) -> bool:
        return self._read_at is not None and self._monotonic() - self._read_at <= STALE_S

    def _names_of(self, consumer: str | None, registry: Registry) -> tuple[str, ...]:
        """Never derived from a name: a hand-made consumer called like a project's is not that project."""
        known = registry.consumers.get(consumer) if consumer is not None else None
        return self._projects.get(consumer, ()) if known is not None and known.managed_by == SYNC_MANAGER else ()

    # -- the background task -------------------------------------------------------------------

    async def refresh(self) -> None:
        """One round: the manifest when it changed, then the lease."""
        await self._follow_manifest()
        table = self._table
        if table is None:
            return
        begun, problem = self._monotonic(), ""
        try:
            body = await asyncio.wait_for(self._fetch(table.url), READ_S)
            self._held, unknown = read_answer(body, table.machines)
            self._read_at = begun
            self._say_boxes(unknown)
        except BadAnswer as exc:
            self._read_at, problem = None, str(exc)
        except Exception as exc:  # no answer: a refused connection, a timeout, ... The type only.
            problem = f"no answer ({type(exc).__name__})"
        self._say_known(problem)

    async def _fetch(self, url: str) -> bytes:
        headers = {"accept": "application/json", "accept-encoding": "identity"}
        # Its own limits too: the library can swallow the cancellation of the limit around the whole read.
        limits = {"timeout": dict.fromkeys(("connect", "read", "write", "pool"), READ_S)}
        request = httpx2.Request("GET", url, headers=headers, extensions=limits)
        response = await self._transport.handle_async_request(request)
        body = bytearray()
        try:
            if response.status_code != 200:
                raise BadAnswer(f"HTTP {response.status_code}")
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    raise BadAnswer(f"the answer is over {MAX_ANSWER_BYTES} bytes")
        finally:
            await response.aclose()
        return bytes(body)

    async def _follow_manifest(self) -> None:
        """A broken manifest keeps the last good table and projects, like the gateway's other files. A
        read that hangs holds up no round, and no second one starts beside it."""
        if self._manifest_read is None:
            self._manifest_read = asyncio.create_task(in_daemon_thread(self._manifest.changed))
        reading = self._manifest_read
        await asyncio.wait({reading}, timeout=READ_S)  # never drops a result, unlike wait_for
        try:
            if not reading.done():
                raise TimeoutError
            self._manifest_read = None
            manifest = reading.result()
        except (ManifestError, OSError, RecursionError) as exc:
            if self._manifest_ok:  # the type only: the manifest's error texts repeat values
                logger.warning(
                    "rig lease: %s cannot be used (%s): the table stays as it was;"
                    " `remoteos-gateway sync-configs --dry-run` says why",
                    self._manifest.path.name,
                    type(exc).__name__,
                )
            self._manifest_ok = False
            return
        self._manifest_ok = True
        if manifest is not None:
            self._apply(manifest)

    def _apply(self, manifest: Manifest) -> None:
        self._projects = {project.consumer: project.names for project in manifest.projects.values()}
        if manifest.rig_lease == self._table:
            return
        self._table = manifest.rig_lease
        self._held, self._read_at = {}, None  # what the old table's server said is about other boxes
        self._said_known, self._said_unknown, self._said_held = None, frozenset(), {}
        if self._table is None:
            logger.info("rig lease: off, no [rig_lease] table")
        else:
            boxes = ", ".join(f"{resource} = {machine}" for resource, machine in self._table.machines.items())
            pace = f"at most {self._table.copy_mb_per_s:g} MB/s" if self._table.copy_mb_per_s else "none"
            logger.info("rig lease: on, %s (%s), copies: %s", self._table.url.partition("?")[0], boxes, pace)

    def _say_known(self, problem: str) -> None:
        known = self._known()
        if known == self._said_known:
            return
        if not known:
            logger.warning("rig lease: UNKNOWN, %s: calls to the rig boxes pass until it is read again", problem)
        elif self._said_known is False:
            logger.info("rig lease: read again")
        self._said_known = known

    def _say_boxes(self, unknown: frozenset[str]) -> None:
        if unknown - self._said_unknown:
            logger.warning("rig lease: no usable entry for %s: calls to it pass", ", ".join(sorted(unknown)))
        self._said_unknown = unknown
        held = {
            resource: hold.holder + (", no copies" if hold.no_copies else "") for resource, hold in self._held.items()
        }
        for resource in sorted(held.keys() | self._said_held.keys()):
            if held.get(resource) == self._said_held.get(resource):
                continue
            if resource in held:
                logger.info("rig lease: %s is held by %s", resource, held[resource])
            else:
                logger.info("rig lease: %s is no longer held", resource)
        self._said_held = held

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        """Run the task. The start does not wait for the first read: until it is done, calls pass."""
        task = asyncio.create_task(self._run())
        try:
            yield
        finally:
            self._stopping = True  # the HTTP library swallows a cancellation now and then
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._manifest_read is not None:
                self._manifest_read.cancel()
            await self._transport.aclose()

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await self.refresh()
            except Exception as exc:  # an unattended task: one bad round never ends it
                logger.error("rig lease: a round failed (%s), trying again", type(exc).__name__)
            if not self._stopping:
                await asyncio.sleep(self._refresh_s)
