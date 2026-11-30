"""The call counter's file, and which process may write it (#151, ``measure.py``).

Only the MANAGED gateway writes it (``serve --write-counter``, set in its systemd unit and off by
default). Any other ``serve`` has no ``CounterFile`` at all. A second writer would fill the file with
its own zeros, and a busy box would look quiet.

The ``flock`` on ``.mcp-calls.lock`` next to the file guards against a second process with the
setting, also one that then finds its port taken: uvicorn runs the start-up before it binds. The
lock file is 0600 in a folder that only our account can write. **Never delete it:** another process
could then lock a new file at the same path. So the owner compares the open file with the path
before each write or delete, and stops for good when they differ.

A process that finds the lock taken never tries again. It would get it when the owner restarts, while
the owner handles the calls. The managed gateway needs no second try: systemd starts it only after
the old process has ended, and that released the lock. If it ever does lose, the log says so and the
count stays unknown until its next restart.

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
        self._given_up = False  # another process has the lock, or ours is not the file at the path any more

    @property
    def locked(self) -> bool:
        return self._lock_fd is not None and not self._given_up

    def take(self) -> bool:
        """Is the file ours, with nothing left of an older one? Tries again after an error (a missing
        folder, a failed delete), but never when another process has the lock."""
        if self._ready or self._given_up:
            return self._ready
        try:
            if self._path is None:
                raise OSError(None, "this process has no account name")
            if not self._path.parent.is_dir():  # airuleset makes these folders, never we
                raise OSError(None, "its folder does not exist")
            if self._lock_fd is None and not self._lock():
                self._give_up("another gateway process writes it, so this one never will (it still flags calls)")
                return False
        except OSError as exc:
            self._cannot_write(exc)
            return False
        with self._guard:
            self._ready = not self._closed and self._still_ours() and self._delete()
        return self._ready

    def write(self, data: bytes) -> None:
        """Replace the file. Only after ``take`` said it is ours."""
        if self._closed:
            return
        try:
            atomic_write(str(self._path), data, mode=COUNTER_MODE, replace=self._replace)
        except _Closed:
            pass  # stopped, or not ours any more; atomic_write removed its temp file
        except OSError as exc:
            self._cannot_write(exc)

    def close(self, *, busy: bool) -> None:
        """Delete the file: without a running gateway nothing is counted. *busy* = a thread may still be
        working on it, so the lock is kept until this process ends."""
        self._closed = True
        with self._guard:
            if self._ready and self._still_ours():
                self._delete()
            self._ready = False
        if self._lock_fd is not None and not busy:
            os.close(self._lock_fd)
            self._lock_fd = None

    def _lock(self) -> bool:
        import fcntl  # POSIX only; imported here so Windows can still import this module

        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(self._lock_path(), flags, PRIVATE_FILE_MODE)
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
            if self._closed or not self._still_ours():
                raise _Closed
            os.replace(temp, target)

    def _lock_path(self) -> str:
        return str(self._path.with_name(LOCK_NAME))

    def _still_ours(self) -> bool:
        """Is the file we locked still the one at the path? If not, another process may own the counter."""
        if self._given_up:
            return False
        ours = os.fstat(self._lock_fd)
        try:
            there = os.lstat(self._lock_path())
        except OSError:
            there = None
        if there is not None and (there.st_dev, there.st_ino) == (ours.st_dev, ours.st_ino):
            return True
        self._give_up("its lock file was deleted or replaced, so it is not written until the next restart")
        return False

    def _give_up(self, why: str) -> None:
        self._given_up, self._ready = True, False
        self._problems.report("gateway", "the call counter", why, logging.ERROR)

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
