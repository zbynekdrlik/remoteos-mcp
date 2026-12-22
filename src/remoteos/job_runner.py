"""The wrapper of a run-once job (#127): the process the OS scheduler starts, outside the server.

``python -I -S job_runner.py <job folder> [<unregister> …]`` runs the command of ``JOB``, leaves its result
in the folder and then runs ``<unregister> …``, which removes the job from the scheduler. ``run_jobs.py``
makes the folder, starts this through the scheduler and reads the result.

- Standard library only, everything imported at the top: an upgrade may replace the installed packages,
  or the whole venv, while the job runs.
- Started by its file path, never ``-m remoteos``: install.ps1 kills every process whose command line
  matches that.
- It holds the ``LOCK`` file for its whole life. The OS releases the lock when the process ends for any
  reason, so "is it still there" needs no pid (reused) and no start time (a clock that is set).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

# The files of a job folder. JOB (argv, cwd, env) is taken by whoever renames or deletes it first: this
# runner, or a server that gave up waiting for it. It is gone once the job runs, because the environment
# may hold secrets.
META = "meta.json"  # name, unregister (for a server that clears up after a lost job)
JOB = "job.json"
TAKEN = "taken.json"
LOCK = "lock"
STARTED = "started.json"
OUTPUT = "output.log"
RESULT = "result.json"  # written last: exit_code, ended_at

EXIT_COULD_NOT_START = 127  # as a POSIX shell answers for a program it cannot start


def take_lock(fd: int, wait: bool) -> bool:
    """Lock the open ``LOCK`` file; ``False`` when another process holds it. Closing ``fd`` releases it."""
    try:
        if sys.platform == "win32":
            msvcrt.locking(fd, msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


def write_json(path: str, value: dict) -> None:
    """All of ``value`` or no file: a reader never sees half of it, not even after a power cut."""
    part = path + ".part"
    with open(part, "w", encoding="utf-8") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def quiet_child() -> dict:
    """``subprocess`` arguments of a child with no window (Windows) or in its own session (POSIX)."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}


def _run(job: dict, output: str) -> int:
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        child = subprocess.Popen(
            job["argv"],
            cwd=job["cwd"],
            env=job["env"],
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=subprocess.STDOUT,
            **quiet_child(),
        )
    except (OSError, ValueError) as e:  # ValueError: a NUL in the command
        os.write(fd, f"remoteos: could not start {job['argv'][0]}: {e}\n".encode())
        return EXIT_COULD_NOT_START
    finally:
        os.close(fd)
    return child.wait()


def _run_and_keep_the_result(folder: str) -> None:
    def path(name: str) -> str:
        return os.path.join(folder, name)

    lock = os.open(path(LOCK), os.O_RDWR)  # open, so locked, until this process ends
    take_lock(lock, wait=True)
    failed = "the command did not run"
    try:
        job = read_json(path(TAKEN))
        os.unlink(path(TAKEN))
        write_json(path(STARTED), {"started_at": time.time()})
        failed = "the result was not kept"
        code = _run(job, path(OUTPUT))
        write_json(path(RESULT), {"exit_code": code, "ended_at": time.time()})
    except Exception as e:  # e.g. the disk is full: nobody reads this process's stderr, so say it there
        with contextlib.suppress(OSError), open(path(OUTPUT), "a", encoding="utf-8") as f:
            f.write(f"remoteos: {failed}: {e}\n")


def main(folder: str, unregister: list[str]) -> int:
    try:
        os.rename(os.path.join(folder, JOB), os.path.join(folder, TAKEN))
    except FileNotFoundError:
        pass  # withdrawn, or launchd started a killed job again: never run the command twice
    else:
        _run_and_keep_the_result(folder)
    # last: `launchctl remove` ends this very process
    if unregister:
        subprocess.call(
            unregister,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **quiet_child(),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
