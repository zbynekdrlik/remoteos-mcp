"""Gateway access log — one JSON line per request, for audit (``remoteos-gateway log``).

Each line carries: time, consumer, machine, HTTP method, JSON-RPC ``method``,
``params.name`` for ``tools/call``, status, outcome and duration, and ``measure_window`` only
when the call reached a box another account holds (#151, ``measure.py``), and ``rig_lease`` only when
it met another project's rig lease (#165: resource, holder, whether it was overridden). It NEVER carries
the bearer token, the machine key, any tool argument, or the reason of an override. Once the file passes
``max_bytes`` the writer moves it to ``<name>.<UTC time>.gz`` (#209: one overwritten ``.1`` held only
two hours of calls). Rotated files older than ``keep_days``, and the oldest above ``keep_files``, are
deleted, so an unattended service cannot fill the disk.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import re
import shutil
import threading
import time
import zlib
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("remoteos.gateway.accesslog")

DEFAULT_ACCESS_LOG_PATH = Path.home() / ".local" / "state" / "remoteos-gateway" / "access.jsonl"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_KEEP_DAYS = 14
# 20 MiB of records compress to about 1 MB, so this is about 200 MB
DEFAULT_KEEP_FILES = 200

# "1" is the single rotated file of the versions before #209; it sorts before every time
_ROTATED = re.compile(r"\.(1|\d{8}T\d{12})(\.gz)?")


def _rotated_files(path: Path) -> list[Path]:
    """The rotated files of *path*, oldest first. One not compressed yet has no ``.gz``."""
    found: dict[str, Path] = {}
    for file in sorted(path.parent.glob(f"{path.name}.*")):
        if match := _ROTATED.fullmatch(file.name[len(path.name) :]):
            found[match[1]] = file  # the .gz sorts last and wins: both exist for a moment
    return [found[stamp] for stamp in sorted(found)]


class AccessLog:
    def __init__(
        self,
        path: Path,
        max_bytes: int = DEFAULT_MAX_BYTES,
        keep_days: float = DEFAULT_KEEP_DAYS,
        keep_files: int = DEFAULT_KEEP_FILES,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.keep_days = keep_days
        self.keep_files = keep_files
        self.tidying: threading.Thread | None = None
        if not self.path.parent.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(self.path.parent, 0o700)
            logger.info("created access-log directory %s (0700)", self.path.parent)

    def write(self, record: dict) -> None:
        """Append *record* as one line. A write failure is logged, never raised to the request."""
        line = (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self._rotate_if_needed()
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError as exc:
            logger.error("access log write to %s FAILED (%s); record was: %s", self.path, exc, line.decode().strip())

    def _rotate_if_needed(self) -> None:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return
        if size < self.max_bytes:
            return
        rotated = self.path.with_name(f"{self.path.name}.{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}")
        os.replace(self.path, rotated)
        logger.info("access log rotated: %s -> %s (%d bytes)", self.path, rotated, size)
        # In a thread: on a busy host the compression takes seconds, and this is the gateway's event loop.
        # One at a time; what a running one misses is done after the next rotation.
        if self.tidying is None or not self.tidying.is_alive():
            self.tidying = threading.Thread(target=self._tidy, name="access-log-tidy", daemon=True)
            self.tidying.start()

    def _tidy(self) -> None:
        for file in _rotated_files(self.path):
            if file.suffix != ".gz":
                self._compress(file)
        self._prune()

    def _compress(self, file: Path) -> None:
        """Replace *file* by its ``.gz``. On a failure it stays, is still read, and the next rotation retries."""
        part, target = file.with_name(file.name + ".gz.part"), file.with_name(file.name + ".gz")
        try:
            times = file.stat()
            os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
            with file.open("rb") as source, gzip.open(part, "wb", compresslevel=6) as packed:
                shutil.copyfileobj(source, packed, 1024 * 1024)
            os.utime(part, ns=(times.st_atime_ns, times.st_mtime_ns))  # its age is that of its records
            os.replace(part, target)
            file.unlink()
        except OSError as exc:
            logger.error("access log %s could not be compressed (%s); it is kept as it is", file, exc)
            try:
                part.unlink(missing_ok=True)
            except OSError as left:
                logger.error("access log: %s could not be deleted (%s)", part, left)

    def _prune(self) -> None:
        files = _rotated_files(self.path)
        oldest_kept = time.time() - self.keep_days * 86400
        for index, file in enumerate(files):
            try:
                if len(files) - index > self.keep_files or file.stat().st_mtime < oldest_kept:
                    file.unlink()
                    logger.info("access log: deleted the old %s", file)
            except OSError as exc:
                logger.error("access log: the old %s could not be deleted (%s)", file, exc)


def _open_text(file: Path):
    if file.suffix != ".gz":
        try:
            return file.open(encoding="utf-8")
        except FileNotFoundError:  # compressed since it was listed
            file = file.with_name(file.name + ".gz")
    return gzip.open(file, "rt", encoding="utf-8")


def read_access_log(path: Path, consumer: str | None = None, tail: int = 20) -> list[dict]:
    """The last *tail* records (oldest first), optionally only for *consumer*.

    Reads from the live file back through the rotated ones, and only as many as it needs.
    Unparseable lines are skipped with a warning (a crash mid-write can leave a partial last line).
    """
    path = Path(path)
    found: list[dict] = []
    for candidate in (path, *reversed(_rotated_files(path))):
        if len(found) >= tail:
            break
        try:
            handle = _open_text(candidate)
        except FileNotFoundError:
            continue
        keep: deque[dict] = deque(maxlen=tail - len(found))
        try:
            with handle:
                for lineno, raw in enumerate(handle, start=1):
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        record = json.loads(raw)
                    except json.JSONDecodeError:
                        logger.warning("access log %s:%d is not valid JSON — skipped", candidate, lineno)
                        continue
                    if consumer is not None and record.get("consumer") != consumer:
                        continue
                    keep.append(record)
        except (OSError, EOFError, zlib.error) as exc:  # a .gz that a power loss cut
            logger.warning("access log %s is damaged (%s); the rest of it is skipped", candidate, exc)
        found = [*keep, *found]
    return found
