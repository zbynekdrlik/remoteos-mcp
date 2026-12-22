"""Run-once jobs (#127): ``TaskCreate(…, schedule="NOW")`` and ``GetTaskStatus("run-…")``.

The OS scheduler holds the process, so a restart or an upgrade of the server does not end the job: each
``platform/<os>/services.py`` has a ``run_once`` that hands ``start`` its shell and its scheduler. This
module owns the job folder and what is read from it; ``job_runner.py`` is the process in between.

A job is one owner-only folder, ``~/.remoteos-mcp/jobs/run-<8 hex>``: its output can hold secrets. The
command and the environment travel in a file there, never in a scheduler argument.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

from remoteos import job_runner
from remoteos.platform.command import decode_output, run_child

log = logging.getLogger("remoteos.run_jobs")

JOB_ID = re.compile(r"run-[0-9a-f]{8}")
OUTPUT_TAIL_BYTES = 20_000
KEEP_S = 7 * 86400
# The runner starts in about a second; a scheduler that has not started it by then will not (on Windows:
# nobody is logged on).
START_TIMEOUT_S = 30
_UNREGISTER_TIMEOUT_S = 30


def jobs_dir() -> Path:
    return Path.home() / ".remoteos-mcp" / "jobs"


def runner_argv(python: str, folder: Path, remove: list[str]) -> list[str]:
    return [python, "-I", "-S", os.path.abspath(job_runner.__file__), str(folder), *remove]


def start(
    name: str,
    argv: Sequence[str],
    launch: Callable[[str, list[str]], object],
    unregister: Callable[[str], list[str]] = lambda job_id: [],
    env: Optional[dict[str, str]] = None,
    python: str = "",
) -> str:
    """Run ``argv`` once, now, outside the server; returns the tool's reply, which names the job's id.

    ``launch(job_id, runner)`` hands the runner's command line to the scheduler and raises when it refuses.
    ``unregister(job_id)`` is the command that removes the job from it (empty: it does so itself).
    ``env`` is the command's whole environment (default: the server's). ``python`` runs the runner.

    Returns only after the runner took the job. Otherwise the job is withdrawn, so an error means that
    the command did not run and never will.
    """
    job = {"argv": list(argv), "cwd": os.getcwd(), "env": dict(os.environ) if env is None else env}
    root = jobs_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _remove_old(root)
    job_id = f"run-{secrets.token_hex(4)}"
    folder = root / job_id
    remove = unregister(job_id)
    folder.mkdir(mode=0o700)
    try:
        (folder / job_runner.LOCK).touch()
        job_runner.write_json(str(folder / job_runner.META), {"name": name, "unregister": remove})
        job_runner.write_json(str(folder / job_runner.JOB), job)
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)  # the write's own error is the one to report
        raise
    try:
        launch(job_id, runner_argv(python or sys.executable, folder, remove))
        _wait_until_started(folder)
    except Exception as e:
        if _withdraw(folder, remove):
            log.warning("run-once job %s did not start (%s)", job_id, type(e).__name__)
            raise
        log.warning("run-once job %s started although its launch failed (%s)", job_id, type(e).__name__)
    log.info("run-once job %s started", job_id)
    return (
        f'Started {job_id} ({name}). It runs outside this server. Read its state, exit code and output '
        f'with GetTaskStatus("{job_id}").'
    )


def _wait_until_started(folder: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while not (folder / job_runner.STARTED).exists():
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"the scheduler accepted the job but did not start it within {START_TIMEOUT_S}s, so it was "
                "withdrawn: nothing ran (on Windows the server's user must be logged on)"
            )
        time.sleep(0.05)


def _withdraw(folder: Path, remove: list[str]) -> bool:
    """Take the job back before the runner takes it; ``False`` when the runner was first."""
    try:
        (folder / job_runner.JOB).unlink()
    except FileNotFoundError:
        return False
    unregister(remove)
    shutil.rmtree(folder)
    return True


def unregister(command: list[str]) -> None:
    """Remove a job from the scheduler; best effort. A job that is already gone fails here too, and no
    scheduler's exit code tells that from a refusal."""
    if not command:
        return
    try:
        code = run_child(command, _UNREGISTER_TIMEOUT_S).returncode
        if code:
            log.warning("removing a run-once job from the scheduler: exit %s (it may be gone already)", code)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        log.warning("removing a run-once job from the scheduler failed (%s)", type(e).__name__)


def _remove_old(root: Path) -> None:
    """Delete the jobs that ended over ``KEEP_S`` ago. The folder's own time is when its last file, the
    result, appeared. A lost job may still be registered (only Windows keeps such an entry)."""
    for folder in root.iterdir():
        try:
            if time.time() - folder.stat().st_mtime < KEEP_S or _is_running(folder):
                continue
            unregister((_read(folder / job_runner.META) or {}).get("unregister", []))
            shutil.rmtree(folder)
        except OSError as e:  # an old folder never stops a new job
            log.warning("removing the old job %s failed (%s)", folder.name, type(e).__name__)


def _is_running(folder: Path) -> bool:
    """The runner holds the job's lock. A free lock is released again at once."""
    try:
        fd = os.open(folder / job_runner.LOCK, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        return not job_runner.take_lock(fd, wait=False)
    finally:
        os.close(fd)


def _read(path: Path) -> Optional[dict]:
    """The file's JSON; ``None`` when there is none (yet)."""
    try:
        return job_runner.read_json(str(path))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def status(job_id: str) -> Optional[dict]:
    """What is known about the job; ``None`` for an id that names none."""
    folder = jobs_dir() / job_id
    if not JOB_ID.fullmatch(job_id) or (meta := _read(folder / job_runner.META)) is None:
        return None
    result = _read(folder / job_runner.RESULT)
    state = "finished"
    if result is None:
        running = _is_running(folder)
        # the runner writes the result, then lets the lock go: a free lock may mean it has just ended
        result = None if running else _read(folder / job_runner.RESULT)
        state = "running" if running else "finished" if result else "lost"
    started = (_read(folder / job_runner.STARTED) or {}).get("started_at")
    output, size = _tail(folder / job_runner.OUTPUT, growing=state == "running")
    info = {
        "task_id": job_id,
        "name": meta["name"],
        "status": state,
        "exit_code": result["exit_code"] if result else None,
        "started_at": _iso(started),
        "ended_at": _iso(result["ended_at"]) if result else None,
        "output": output,
        "output_truncated": size > OUTPUT_TAIL_BYTES,
        "output_bytes": size,
        "output_file": str(folder / job_runner.OUTPUT),
    }
    if state == "lost":
        info["note"] = (
            "The job's process is gone without an exit code: it was killed, the machine restarted, or the "
            "result could not be written (then the output's last line says why)."
        )
    return info


def _iso(seconds: Optional[float]) -> Optional[str]:
    return None if seconds is None else datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def _tail(path: Path, growing: bool) -> tuple[str, int]:
    """The last ``OUTPUT_TAIL_BYTES`` of the output as text, and the size of all of it.

    A UTF-8 character that the cut, or a job still writing (``growing``), leaves incomplete is dropped:
    on Windows one such byte would make ``decode_output`` read its whole line in the OEM page.
    """
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - OUTPUT_TAIL_BYTES))
            raw = f.read(OUTPUT_TAIL_BYTES)
    except FileNotFoundError:
        return "", 0
    if size > OUTPUT_TAIL_BYTES:
        for _ in range(3):
            if raw[:1] and 0x80 <= raw[0] < 0xC0:
                raw = raw[1:]
    if growing:
        for back in range(1, min(3, len(raw)) + 1):
            lead = raw[-back]
            if lead >= 0xC0:  # the first byte of a character of 2, 3 or 4 bytes
                if back < 2 + (lead >= 0xE0) + (lead >= 0xF0):
                    raw = raw[:-back]
                break
    return decode_output(raw, stream="job output"), size
