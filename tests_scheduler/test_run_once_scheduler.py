"""A run-once job (#127) through the REAL systemd (Linux) and launchd (macOS): the `run-once` CI job.

Its own directory, which the normal run never collects (testpaths = tests): on Linux it needs passwordless
sudo, as every installed box has. Windows' scheduler is tested in tests_windows/test_run_once_windows.py.
"""

from __future__ import annotations

import getpass
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from remoteos import run_jobs
from remoteos.platform import get_services

MACOS = sys.platform == "darwin"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))


def _start(command: str) -> str:
    return get_services().run_once("real job", command).split()[1]


def _until(what, seconds: float = 60):
    deadline = time.monotonic() + seconds
    while not (value := what()):
        assert time.monotonic() < deadline, "not within the time"
        time.sleep(0.2)
    return value


def _ended(job_id: str) -> dict:
    return _until(lambda: (info := run_jobs.status(job_id))["status"] != "running" and info)


def _registered(job_id: str) -> bool:
    """The scheduler still knows the job."""
    if MACOS:
        known = subprocess.run(["launchctl", "list", f"com.remoteos.{job_id}"], capture_output=True)
        return known.returncode == 0
    unit = ["systemctl", "show", "-p", "ActiveState", "--value", f"remoteos-{job_id}.service"]
    return subprocess.run(unit, capture_output=True, text=True, check=True).stdout.strip() != "inactive"


def test_a_job_runs_as_this_user_and_what_it_left_running_outlives_it(tmp_path):
    pid_file = tmp_path / "pid"
    job_id = _start(f"id -un; (sleep 300 & echo $! > '{pid_file}'); exit 3")
    info = _ended(job_id)
    assert (info["status"], info["exit_code"], info["output"]) == ("finished", 3, f"{getpass.getuser()}\n")
    _until(lambda: not _registered(job_id))
    os.kill(int(pid_file.read_text()), signal.SIGKILL)  # raises when it did not outlive the job


def test_a_killed_job_is_lost_and_does_not_run_again(tmp_path):
    ran = tmp_path / "ran"
    job_id = _start(f"echo $$ >> '{ran}'; exec sleep 300")
    _until(lambda: ran.exists() and ran.read_text().strip())
    assert _registered(job_id)
    assert run_jobs.status(job_id)["status"] == "running"
    shell = int(ran.read_text())
    psutil.Process(shell).parent().kill()  # the runner
    assert _ended(job_id)["status"] == "lost"
    os.kill(shell, signal.SIGKILL)  # systemd keeps the unit (failed) for as long as the command runs on
    _until(lambda: not _registered(job_id))  # launchd starts the runner again: it only removes itself
    assert run_jobs.status(job_id)["status"] == "lost"
    assert ran.read_text() == f"{shell}\n"
