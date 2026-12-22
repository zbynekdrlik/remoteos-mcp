"""A read-only root made writable for one small write (#174): what the updater needs of it.

A camera-box cam and a media box run with ``/`` mounted ``ro``. ``install-linux.sh`` opens and
closes its own write window (``installers/install-linux/35-window.sh``); this is the same contract
for the updater's attempt record: remount rw, write, sync, remount ro, read the mode back, and fail
by name when it is not ``ro``. A root mounted ``rw`` is never remounted.

Shared with the installer: its lock, so neither sees the other's open window as a ``rw`` root, and
its mark in ``/run``, which says that a ``rw`` root is a window somebody was killed in.

Stdlib only: the updater must be able to log its decisions on a box whose packages are broken.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("remoteos.ro_window")

MOUNTINFO = "/proc/self/mountinfo"
LOCK_FILE = "/run/remoteos-mcp-install.lock"
WINDOW_MARK = "/run/remoteos-mcp-install.window"
# A remount or a sync that hangs (a failing disk) must not leave the run waiting for ever.
COMMAND_TIMEOUT_S = 60


class WindowError(OSError):
    """The window did not open, or the root did not go back to read-only."""


class LockHeld(WindowError):
    """An installer run is in progress."""


def _root_mount() -> tuple[str, str]:
    """The mount options and the filesystem type of ``/`` now; empty strings where there is no /proc."""
    try:
        lines = Path(MOUNTINFO).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", ""
    found = ("", "")
    for line in lines:  # the last one is the mount on top
        fields = line.split()
        if len(fields) > 9 and fields[4] == "/":
            tail = fields[fields.index("-") + 1:]
            found = (f"{fields[5]},{tail[2]}", tail[0])
    return found


def _reads_ro() -> bool:
    return "ro" in _root_mount()[0].split(",")


def root_is_read_only() -> bool:
    """Is ``/`` read-only, a window that was left open in it included?"""
    return _reads_ro() or (os.path.exists(WINDOW_MARK) and _root_mount() != ("", ""))


def _device(path: str) -> int:
    return os.stat(path).st_dev


def is_on_read_only_root(path: str) -> bool:
    """Is ``path`` on a read-only root's own filesystem (not on a tmpfs mounted there)?"""
    if not root_is_read_only():
        return False
    try:
        return _device(path) == _device("/")
    except OSError:
        return True


def _run(*argv: str) -> str:
    """Run it; what went wrong, or nothing."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=COMMAND_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{argv[0]}: {type(exc).__name__}"
    return "" if done.returncode == 0 else f"{argv[0]} exit {done.returncode}: {done.stderr.strip()}"


def _close() -> None:
    _run("sync", "-f", "/")  # the ro remount writes the filesystem out too
    error = _run("mount", "-o", "remount,ro", "/")
    if not _reads_ro():
        raise WindowError(
            f"the root filesystem is NOT read-only after the write window "
            f"(mounted '{_root_mount()[0]}'; {error or 'mount reported no error'}); fuser -vm / names who writes"
        )
    Path(WINDOW_MARK).unlink(missing_ok=True)


@contextmanager
def _install_lock() -> Iterator[None]:
    import fcntl  # not on Windows

    lock = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockHeld(f"an installer run holds {LOCK_FILE}") from exc
        yield
    finally:
        os.close(lock)


def close_leftover() -> None:
    """Close a window that a killed run, or one whose root was busy, left open. Raises OSError when it
    does not close. The window of an installer that runs now is left alone."""
    if not os.path.exists(WINDOW_MARK):
        return
    try:
        with _install_lock():
            if os.path.exists(WINDOW_MARK):
                log.warning("ro_window: an earlier run left the read-only root writable: closing its window")
                _close()
    except LockHeld as exc:
        log.info("ro_window: %s: its window is left alone", exc)


@contextmanager
def write_window() -> Iterator[None]:
    """The root is writable inside, whatever it is outside. On a ``rw`` root nothing is remounted."""
    if sys.platform != "linux" or not root_is_read_only():
        yield
        return
    with _install_lock():
        if _root_mount()[1] == "overlay":
            raise WindowError("the root is an overlay mounted read-only: it is never remounted")
        # A stop of the unit waits until the window is closed again.
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT, signal.SIGHUP})
        try:
            Path(WINDOW_MARK).touch()
            try:
                error = _run("mount", "-o", "remount,rw", "/")
                if error:
                    raise WindowError(f"the read-only root could not be made writable: {error}")
                yield
            finally:
                _close()
            log.info("ro_window: the root was writable for one write and is read-only again")
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
