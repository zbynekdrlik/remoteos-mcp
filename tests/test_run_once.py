"""TaskCreate(schedule="NOW") and GetTaskStatus("run-…"): one long job, outside the server (#127).

Only the OS scheduler is faked: shims named ``sudo``, ``systemd-run`` and ``launchctl`` on PATH log their
arguments and start the real runner detached, as the real ones do. The runner, the shell, the job folder,
the lock and the status are real. Windows' own scheduler is tested in tests_windows/test_run_once_windows.py.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import psutil
import pytest
from fake_console_child import assert_runs_powershell, popen_answered_by, run_result

from remoteos import job_runner, run_jobs
from remoteos.platform.linux import services as linux_services
from remoteos.platform.mac import services as mac_services
from remoteos.platform.win import services as win_services
from remoteos.tools import shell, system, tasks

_SUDO = """#!/bin/sh
echo "sudo $*" >> "$SHIM_LOG"
[ "$1" = -n ] && shift
exec "$@"
"""
# systemd-run and `launchctl submit`: everything after "--" is the program, started in its own session
_STARTER = """#!/bin/sh
echo "$(basename "$0") $*" >> "$SHIM_LOG"
[ -z "$SHIM_FAILS" ] || { echo "$SHIM_FAILS" >&2; exit 1; }
[ "$1" = remove ] && exit 0
[ -z "$SHIM_NEVER_STARTS" ] || exit 0
while [ "$1" != -- ]; do shift; done
shift
setsid -f "$@" >/dev/null 2>&1 </dev/null
"""


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A home folder and a scheduler of our own; yields the scheduler's log."""
    shims = tmp_path / "shims"
    shims.mkdir()
    for name, text in (("sudo", _SUDO), ("systemd-run", _STARTER), ("launchctl", _STARTER)):
        (shims / name).write_text(text)
        (shims / name).chmod(0o755)
    log = tmp_path / "scheduler.log"
    log.write_text("")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHIM_LOG", str(log))
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    return log


def _start(command: str, name: str = "job") -> str:
    reply = system.TaskCreate(name, command, "NOW")
    job_id = reply.split()[1]
    assert run_jobs.JOB_ID.fullmatch(job_id), reply
    assert f'GetTaskStatus("{job_id}")' in reply
    return job_id


def _status(job_id: str) -> dict:
    return json.loads(tasks.GetTaskStatus(job_id))


def _until(job_id: str, status: str, seconds: float = 20) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        info = _status(job_id)
        if info["status"] == status:
            return info
        assert time.monotonic() < deadline, info
        time.sleep(0.05)


def _runner(job_id: str) -> psutil.Process:
    [found] = [p for p in psutil.process_iter() if job_id in " ".join(_cmdline(p))]
    return found


def _cmdline(process: psutil.Process) -> list[str]:
    try:
        return process.cmdline()
    except psutil.Error:
        return []


def _wait_for(path: Path, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.05)


# --------------------------------------------------------------------------- a job from start to end


def test_a_job_reports_its_output_exit_code_and_times(box):
    info = _until(_start("echo 'Žltý kôň'; echo problém >&2; exit 3", "my job"), "finished")
    assert (info["name"], info["exit_code"]) == ("my job", 3)
    assert info["output"] == "Žltý kôň\nproblém\n"
    assert info["output_truncated"] is False
    assert info["started_at"] <= info["ended_at"]


def test_a_running_job_shows_what_it_wrote_so_far(box, tmp_path):
    go = tmp_path / "go"
    job_id = _start(f"echo first; while [ ! -e '{go}' ]; do sleep 0.05; done; echo second")
    deadline = time.monotonic() + 10
    while (info := _status(job_id))["output"] != "first\n":
        assert time.monotonic() < deadline, info
        time.sleep(0.05)
    assert (info["status"], info["exit_code"], info["ended_at"]) == ("running", None, None)
    go.touch()
    assert _until(job_id, "finished")["output"] == "first\nsecond\n"


def test_the_job_is_no_child_of_the_server(box, tmp_path):
    go = tmp_path / "go"
    job_id = _start(f"while [ ! -e '{go}' ]; do sleep 0.05; done")
    assert os.getpid() not in [p.pid for p in _runner(job_id).parents()]
    go.touch()
    _until(job_id, "finished")


def test_what_the_command_left_running_does_not_keep_the_job_running(box, tmp_path):
    pid_file = tmp_path / "pid"
    job_id = _start(f"sleep 60 & echo $! > '{pid_file}'")
    try:
        assert _until(job_id, "finished", 10)["exit_code"] == 0
    finally:
        os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_a_killed_job_reads_lost_never_running(box):
    job_id = _start("echo begun; sleep 60")
    runner = _runner(job_id)
    children = runner.children(recursive=True)
    runner.kill()
    try:
        info = _until(job_id, "lost")
        assert info["exit_code"] is None
        assert "without an exit code" in info["note"]
    finally:
        for child in children:
            child.kill()


def test_a_job_that_ends_while_its_status_is_read_is_finished_not_lost(box, monkeypatch):
    # the result is written just before the lock is released: read again once the lock is free
    job_id = _start("true")
    _until(job_id, "finished")
    result = run_jobs.jobs_dir() / job_id / job_runner.RESULT
    late = result.read_text()
    result.unlink()

    def _released(folder):
        result.write_text(late)
        return False

    monkeypatch.setattr(run_jobs, "_is_running", _released)
    assert _status(job_id)["status"] == "finished"


def test_a_long_output_is_cut_to_its_tail_and_says_so(box):
    info = _until(_start("yes ž | head -n 40000; echo end"), "finished")
    assert info["output_truncated"] is True
    assert info["output_bytes"] == 40000 * 3 + 4
    assert info["output"].endswith("ž\nend\n")
    assert len(info["output"].encode()) <= run_jobs.OUTPUT_TAIL_BYTES
    assert "\ufffd" not in info["output"]  # the cut never splits a character
    assert Path(info["output_file"]).stat().st_size == info["output_bytes"]


def test_a_shell_that_cannot_start_is_a_finished_job_with_exit_127(box, monkeypatch):
    monkeypatch.setattr(linux_services, "LINUX_SHELL", "/nowhere/bash")
    info = _until(_start("true"), "finished")
    assert info["exit_code"] == 127
    assert "remoteos: could not start /nowhere/bash" in info["output"]


def test_a_command_no_process_can_be_started_with_is_a_finished_job_too(box):
    info = _until(_start("echo a\0b"), "finished")  # Popen: ValueError, not OSError
    assert info["exit_code"] == 127
    assert "remoteos: could not start" in info["output"]


def test_a_result_that_cannot_be_written_is_said_in_the_output(box):
    job_id = _start('cd "$HOME"/.remoteos-mcp/jobs/run-* && mkdir result.json.part; exit 4')
    info = _until(job_id, "lost")
    assert "remoteos: the result was not kept" in info["output"]
    assert "could not be written" in info["note"]


def test_a_job_that_fails_before_its_command_says_that_nothing_ran(box, tmp_path, monkeypatch):
    # the runner has taken the job, so TaskCreate cannot withdraw it: the status must not read "it ran"
    monkeypatch.setattr(run_jobs, "START_TIMEOUT_S", 1)
    real = linux_services._run

    def _blocks_the_start_file(cmd, **kwargs):
        [folder] = run_jobs.jobs_dir().iterdir()
        (folder / f"{job_runner.STARTED}.part").mkdir()
        real(cmd, **kwargs)

    monkeypatch.setattr(linux_services, "_run", _blocks_the_start_file)
    ran = tmp_path / "ran"
    info = _until(_start(f"touch '{ran}'"), "lost")
    assert "remoteos: the command did not run" in info["output"]
    assert not ran.exists()


def test_half_a_character_at_the_end_of_a_running_job_is_left_for_the_next_read(box, tmp_path):
    go = tmp_path / "go"
    job_id = _start(f"printf 'a\\305'; while [ ! -e '{go}' ]; do sleep 0.05; done; printf '\\276'")
    deadline = time.monotonic() + 10
    while (info := _status(job_id))["output_bytes"] != 2:
        assert time.monotonic() < deadline, info
        time.sleep(0.05)
    assert info["output"] == "a"
    go.touch()
    assert _until(job_id, "finished")["output"] == "až"


# --------------------------------------------------------------------------- what is kept, and for whom


def test_the_job_folder_is_owner_only_and_the_environment_is_not_kept(box, monkeypatch):
    monkeypatch.setenv("JOB_SECRET", "s3cret")
    job_id = _start('echo "[$JOB_SECRET]"')
    assert _until(job_id, "finished")["output"] == "[s3cret]\n"  # the same environment as Shell
    root = run_jobs.jobs_dir()
    folder = root / job_id
    assert [stat.S_IMODE(p.stat().st_mode) for p in (root, folder)] == [0o700, 0o700]
    (folder / job_runner.OUTPUT).unlink()
    assert not [p for p in folder.iterdir() if "s3cret" in p.read_text()]


def test_the_command_is_in_no_scheduler_argument(box):
    _until(_start("echo in-the-file-only"), "finished")
    assert "in-the-file-only" not in box.read_text()


def test_jobs_older_than_seven_days_are_removed_at_the_next_start(box):
    old, recent = _start("true"), _start("true")
    for job_id in (old, recent):
        _until(job_id, "finished")
    root = run_jobs.jobs_dir()
    week = 7 * 86400
    os.utime(root / old, (time.time() - week - 60,) * 2)
    os.utime(root / recent, (time.time() - week + 60,) * 2)
    _start("true")
    assert not (root / old).exists()
    assert (root / recent).exists()


def test_a_job_running_for_over_seven_days_is_kept(box, tmp_path):
    go = tmp_path / "go"
    job_id = _start(f"while [ ! -e '{go}' ]; do sleep 0.05; done")
    os.utime(run_jobs.jobs_dir() / job_id, (time.time() - 8 * 86400,) * 2)
    _start("true")
    assert _status(job_id)["status"] == "running"
    go.touch()
    _until(job_id, "finished")


# --------------------------------------------------------------------------- a job that does not start


def test_a_scheduler_that_refuses_is_an_error_and_leaves_nothing(box, monkeypatch):
    monkeypatch.setenv("SHIM_FAILS", "sudo: a password is required")
    with pytest.raises(Exception, match="a password is required"):
        system.TaskCreate("job", "true", "NOW")
    assert list(run_jobs.jobs_dir().iterdir()) == []


def test_a_job_that_cannot_be_prepared_leaves_nothing(box, monkeypatch):
    real = job_runner.write_json

    def _disk_full(path, value):
        if path.endswith(job_runner.JOB):
            raise OSError("No space left on device")
        real(path, value)

    monkeypatch.setattr(job_runner, "write_json", _disk_full)
    with pytest.raises(Exception, match="No space left"):
        system.TaskCreate("job", "true", "NOW")
    assert list(run_jobs.jobs_dir().iterdir()) == []


def test_a_job_the_scheduler_never_starts_is_withdrawn(box, monkeypatch):
    monkeypatch.setenv("SHIM_NEVER_STARTS", "1")
    monkeypatch.setattr(run_jobs, "START_TIMEOUT_S", 0.3)
    with pytest.raises(Exception, match="did not start it within 0.3s.*nothing ran"):
        system.TaskCreate("job", "true", "NOW")
    assert list(run_jobs.jobs_dir().iterdir()) == []


def test_a_job_that_started_although_the_scheduler_call_failed_is_reported_as_started(box, monkeypatch):
    real = linux_services._run

    def _fails_after_starting(cmd, **kwargs):
        real(cmd, **kwargs)
        _wait_for(next(run_jobs.jobs_dir().iterdir()) / job_runner.STARTED)
        raise RuntimeError("the reply was lost")

    monkeypatch.setattr(linux_services, "_run", _fails_after_starting)
    assert _until(_start("echo ran"), "finished")["output"] == "ran\n"


def test_a_linux_box_without_systemd_gets_a_clear_error(box, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))  # the Home Assistant app
    with pytest.raises(Exception, match="needs systemd.*setsid -f"):
        system.TaskCreate("job", "true", "NOW")


@pytest.mark.parametrize("job_id", ["run-00000000", "run-../../etc", "run-", "nope"])
def test_an_unknown_job_is_not_found(box, job_id):
    with pytest.raises(Exception, match=f"Task {job_id} not found"):
        tasks.GetTaskStatus(job_id)


# --------------------------------------------------------------------------- each OS's scheduler


def test_linux_runs_the_job_as_the_server_user_in_its_own_unit(box):
    job_id = _start("true")
    _until(job_id, "finished")
    sudo, unit = box.read_text().splitlines()
    assert sudo.startswith("sudo -n systemd-run ")
    assert f"--collect --unit=remoteos-{job_id} " in unit
    assert f" --uid={os.geteuid()} " in unit
    assert " --property=KillMode=process " in unit


def test_linux_as_root_needs_no_sudo(box, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    _until(_start("true"), "finished")
    [unit] = box.read_text().splitlines()
    assert unit.startswith("systemd-run ") and "--uid" not in unit


@pytest.fixture
def mac(box, monkeypatch):
    monkeypatch.setattr(system, "get_services", lambda: mac_services)
    monkeypatch.setattr(mac_services, "MACOS_SHELL", "/bin/bash")  # no zsh on the Linux runner
    return box


def _lines_within(log: Path, count: int, seconds: float = 10) -> list[str]:
    deadline = time.monotonic() + seconds
    while len(lines := log.read_text().splitlines()) < count:
        assert time.monotonic() < deadline, lines
        time.sleep(0.05)
    return lines


def test_macos_removes_the_submitted_job_after_its_result(mac):
    # launchd starts a submitted job again and again until its label is removed
    job_id = _start("echo mac")
    assert _until(job_id, "finished")["output"] == "mac\n"
    submit, remove = _lines_within(mac, 2)
    assert submit.startswith(f"launchctl submit -l com.remoteos.{job_id} -- ")
    assert remove == f"launchctl remove com.remoteos.{job_id}"


def test_a_job_launchd_starts_again_runs_nothing_and_removes_itself(mac, tmp_path):
    ran = tmp_path / "ran"
    job_id = _start(f"echo x >> '{ran}'; sleep 60")
    _wait_for(ran)
    runner = _runner(job_id)
    argv = runner.cmdline()
    children = runner.children(recursive=True)
    runner.kill()
    for child in children:
        child.kill()
    _until(job_id, "lost")
    assert subprocess.run(argv, timeout=20).returncode == 0
    assert ran.read_text() == "x\n"
    assert _lines_within(mac, 2)[-1] == f"launchctl remove com.remoteos.{job_id}"
    assert _status(job_id)["status"] == "lost"
    # also when its folder is gone: launchd would otherwise start it again forever
    shutil.rmtree(run_jobs.jobs_dir() / job_id)
    assert subprocess.run(argv, timeout=20).returncode == 0
    assert _lines_within(mac, 3)[-1] == f"launchctl remove com.remoteos.{job_id}"


def test_a_removal_the_scheduler_refuses_is_logged_by_its_exit_code(caplog):
    run_jobs.unregister(["/bin/sh", "-c", "echo secret-name >&2; exit 5"])
    assert "exit 5" in caplog.text and "secret-name" not in caplog.text


def test_windows_registers_an_unlimited_task_that_runs_the_runner_windowless(windows_python, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "it's home"))
    calls = []

    def _scheduler(cmd, **kwargs):
        calls.append(list(cmd))
        [folder] = run_jobs.jobs_dir().iterdir()
        job = json.loads((folder / job_runner.JOB).read_text())
        assert_runs_powershell(job["argv"], windows_python, "'a' | Set-Content x")  # as Shell runs it
        (folder / job_runner.JOB).unlink()  # the runner took it
        (folder / job_runner.STARTED).write_text('{"started_at": 1}')
        return run_result(kwargs)

    monkeypatch.setattr("subprocess.Popen", popen_answered_by(_scheduler))
    job_id = win_services.run_once("n", "'a' | Set-Content x").split()[1]
    [argv] = calls
    script = argv[-1]
    assert str(windows_python.with_name("pythonw.exe")) in script
    assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in script
    assert f"schtasks /Run /TN 'RemoteOS-{job_id}'" in script
    assert "it''s home" in script  # a path is a literal (#39)
    assert "Set-Content" not in script
    meta = json.loads((run_jobs.jobs_dir() / job_id / job_runner.META).read_text())
    assert meta["unregister"] == ["schtasks", "/Delete", "/TN", f"RemoteOS-{job_id}", "/F"]


def test_the_runner_never_matches_what_the_windows_installer_kills(box):
    # install.ps1 Stop-RemoteOSServer: -m remoteos, start-remoteos
    line = " ".join(run_jobs.runner_argv("python", Path("C:/Users/x/.remoteos-mcp/jobs/run-0"), []))
    assert "-m remoteos" not in line and "start-remoteos" not in line


# --------------------------------------------------------------------------- where callers are sent


def test_shell_names_the_exact_call():
    message = shell.timeout_message(5)
    doc = " ".join(shell.Shell.__doc__.split())
    for text in (message, doc):
        assert 'schedule="NOW"' in text
        assert 'GetTaskStatus("run-…")' in text


def test_other_schedules_still_create_scheduled_tasks(monkeypatch):
    created = []
    monkeypatch.setattr(
        system, "get_services", lambda: type("S", (), {"task_create": lambda *a: created.append(a) or "ok"})
    )
    assert system.TaskCreate("n", "c", "DAILY") == "ok"
    assert created == [("n", "c", "DAILY")]
