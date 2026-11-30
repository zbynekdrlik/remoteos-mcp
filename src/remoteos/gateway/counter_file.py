"""The call counter's file, and which process may write it (#151, ``measure.py``).

Only ONE process owns the file. A second gateway (a manual ``serve`` on another port, or one that
then finds its port taken) would delete it or fill it with its own zeros, and a busy box would look
quiet. The owner holds a ``flock`` on ``.mcp-calls.lock`` next to the file. That path is the same for
every process that would write this counter, whatever its ``$HOME``. The lock file is 0600 in a folder
that only our account can write, so no other account can open or replace it. Anyone else never writes
or deletes the counter. It tries again every round, so a restarted gateway takes over.

Every call here may hang (a broken disk), so callers use ``bounded`` threads. A stuck thread cannot
be stopped and may finish after the stop:

- A write asks "closed?" again at its final rename, under the lock that ``close`` uses for its delete.
- If a thread is still busy, the process keeps the ``flock`` until it ends. The system releases it
  only when all its threads are gone, so the next owner's delete comes after anything they did.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from pathlib import Path

from remoteos.gateway.fileops import PRIVATE_FILE_MODE, atomic_write
from remoteos.gateway.measure_registry import ProblemLog

COUNTER_NAME = "mcp-calls.json"
LOCK_NAME = ".mcp-calls.lock"
COUNTER_MODE = 0o644  # preflight reads it from every account; it holds only box names, counts and times


class _Closed(Exception):
    pass


class CounterFile:
    def __init__(self, path: Path | None, problems: ProblemLog) -> None:
        """*path* None = this process has no account name, so no file."""
        self._path = path
        self._problems = problems
        self._guard = threading.Lock()  # closed? + the rename or delete that depends on it; short
        self._closed = False
        self._lock_fd: int | None = None
        self._ready = False

    def take(self) -> bool:
        """Is the file ours, with nothing left of an older one? Tries when it is not (yet)."""
        if self._ready:
            return True
        try:
            if self._path is None:
                raise OSError(None, "this process has no account name")
            if not self._path.parent.is_dir():  # airuleset makes these folders, never we
                raise OSError(None, "its folder does not exist")
            if self._lock_fd is None and not self._lock(str(self._path.with_name(LOCK_NAME))):
                self._problems.report(
                    "gateway", "the call counter", "another gateway process writes it; this one still flags calls"
                )
                return False
        except OSError as exc:
            self._cannot_write(exc)
            return False
        with self._guard:
            self._ready = not self._closed and self._delete()
        return self._ready

    def write(self, data: bytes) -> None:
        """Replace the file. Only after ``take`` said it is ours."""
        if self._closed:
            return
        try:
            atomic_write(str(self._path), data, mode=COUNTER_MODE, replace=self._replace)
        except _Closed:
            pass  # the stop was faster; atomic_write removed its temp file
        except OSError as exc:
            self._cannot_write(exc)

    def close(self, *, busy: bool) -> None:
        """Delete the file: without a running gateway nothing is counted. *busy* = a thread may still be
        working on it, so the lock is kept until this process ends."""
        self._closed = True
        with self._guard:
            if self._ready:
                self._delete()
            self._ready = False
        if self._lock_fd is not None and not busy:
            os.close(self._lock_fd)
            self._lock_fd = None

    def _lock(self, path: str) -> bool:
        import fcntl  # POSIX only; imported here so Windows can still import this module

        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(path, flags, PRIVATE_FILE_MODE)
        try:
            os.fchmod(fd, PRIVATE_FILE_MODE)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        self._lock_fd = fd
        return True

    def _replace(self, temp: str, target: str) -> None:
        with self._guard:
            if self._closed:
                raise _Closed
            os.replace(temp, target)

    def _delete(self) -> bool:
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(str(self._path))
        except OSError as exc:
            self._problems.report(
                "gateway", "the old call counter", f"cannot be deleted ({exc.strerror})", logging.ERROR
            )
            return False
        return True

    def _cannot_write(self, exc: OSError) -> None:
        self._problems.report(
            "gateway", "the call counter", f"cannot be written ({exc.strerror or type(exc).__name__})"
        )
