"""TaskCreate(schedule="NOW") through the real Windows Task Scheduler and PowerShell 5.1 (#127)."""

from __future__ import annotations

import json
import os
import time

import psutil
import pytest

from remoteos import run_jobs
from remoteos.platform.command import powershell_argv, run_command
from remoteos.platform.win import services
from remoteos.tools import system, tasks

SLOVAK = "Žltý kôň – €"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """The job folders in a profile of the test's own, with a quote and a space in its path."""
    folder = tmp_path / "it's a profile"
    folder.mkdir()
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder


def _start(command: str) -> str:
    return system.TaskCreate("windows job", command, "NOW").split()[1]


def _until(job_id: str, done, seconds: float = 90) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        info = json.loads(tasks.GetTaskStatus(job_id))
        if done(info):
            return info
        assert time.monotonic() < deadline, info
        time.sleep(0.3)


def _finished(info: dict) -> bool:
    return info["status"] == "finished"


def _runner(job_id: str) -> psutil.Process:
    found = []
    for process in psutil.process_iter():
        try:
            if process.name().lower() == "pythonw.exe" and job_id in " ".join(process.cmdline()):
                found.append(process)
        except psutil.Error:
            continue
    [runner] = found
    return runner


def _entries(job_id: str) -> str:
    return run_command(powershell_argv(f"@(Get-ScheduledTask -TaskName '*{job_id}*').Count"))


@pytest.mark.parametrize("session_zero", [False, True], ids=["as-the-runner", "server-in-session-0"])
def test_a_job_reports_its_output_and_exit_code_and_its_task_is_deleted(session_zero, monkeypatch):
    if session_zero:  # the S4U logon of a server in session 0, whatever session the CI runner has
        script = services._RUN_ONCE_SCRIPT.replace("SessionId -eq 0", "SessionId -ge 0")
        assert script != services._RUN_ONCE_SCRIPT
        monkeypatch.setattr(services, "_RUN_ONCE_SCRIPT", script)
    job_id = _start(f'"{SLOVAK}"; cmd /c "echo from cmd"; Write-Error "chyba"; exit 3')
    info = _until(job_id, _finished)
    assert info["exit_code"] == 3
    assert info["output"].startswith(f"{SLOVAK}\nfrom cmd\n"), info
    assert "chyba" in info["output"]
    deadline = time.monotonic() + 60
    while _entries(job_id) != "0":
        assert time.monotonic() < deadline, "the scheduled task is still registered"
        time.sleep(1)


def test_a_running_job_is_outside_the_server_and_a_killed_one_is_lost():
    job_id = _start('"begun"; Start-Sleep -Seconds 300')
    info = _until(job_id, lambda i: "begun" in i["output"])
    assert info["status"] == "running"
    runner = _runner(job_id)
    assert os.getpid() not in [p.pid for p in runner.parents()]
    children = runner.children(recursive=True)
    runner.kill()
    for child in children:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            continue
    assert _until(job_id, lambda i: i["status"] != "running")["status"] == "lost"
    run_jobs.unregister(["schtasks", "/Delete", "/TN", f"RemoteOS-{job_id}", "/F"])
    assert _entries(job_id) == "0"
