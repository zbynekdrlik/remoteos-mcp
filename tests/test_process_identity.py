"""A PID that was given out again: the name, the figures and a kill belong to the program that has it now (#222).

psutil's ``process_iter()`` keeps one object per PID between calls. On Windows that object remembers its
name, so here a kept object of an earlier process is put in, as such a PC has it. The processes are real.
"""

from __future__ import annotations

import subprocess
import sys
import time

import psutil
import pytest

from remoteos import process_mgr

DEAD = "zz-dead-program.exe"
BUSY = "while True: pass"


@pytest.fixture
def child():
    process = subprocess.Popen([sys.executable, "-c", BUSY])
    try:
        yield process
    finally:
        process.kill()
        process.wait(10)
        psutil._pmap.pop(process.pid, None)
        process_mgr._last.pop(process.pid, None)


@pytest.fixture
def reused(child):
    """The child has the PID of a program that ended."""
    kept = psutil.Process(child.pid)
    kept._ident = (child.pid, kept.create_time() - 1000.0)
    kept._name = DEAD  # what Windows' name() answers from
    kept.name = lambda: DEAD  # the same on the other systems
    kept.cpu_percent()
    kept._last_proc_cpu_times = kept._last_proc_cpu_times._replace(user=500.0)  # what the dead program had used
    psutil._pmap[child.pid] = kept
    process_mgr._last[child.pid] = (kept._ident[1], kept)
    assert kept != psutil.Process(child.pid), "the kept object is not another process: psutil's internals changed"
    assert next(p for p in psutil.process_iter(["name"]) if p.pid == child.pid).info["name"] == DEAD
    return child


def row(pid: int) -> list[str]:
    lines = process_mgr.list_processes(limit=100_000).splitlines()
    [found] = [line for line in lines if line.split()[0] == str(pid)]
    return found.split()


def test_the_list_names_the_program_that_has_the_pid_now(reused):
    assert DEAD not in process_mgr.list_processes(limit=100_000)
    assert row(reused.pid)[1] == psutil.Process(reused.pid).name()


def test_the_filter_does_not_find_the_dead_program(reused):
    assert str(reused.pid) not in process_mgr.list_processes(filter_name=DEAD, limit=100_000).split()


def test_a_kill_by_name_reaches_the_program_that_has_the_pid_now(reused, monkeypatch):
    name = psutil.Process(reused.pid).name()
    monkeypatch.setattr(psutil, "pids", lambda: [reused.pid])  # never another Python on this machine
    assert process_mgr.kill_process(name=name) == f"Killed: {name} (PID {reused.pid})"
    assert reused.wait(10) != 0


def test_a_kill_by_the_dead_name_kills_nothing(reused, monkeypatch):
    monkeypatch.setattr(psutil, "pids", lambda: [reused.pid])
    with pytest.raises(RuntimeError, match="No process matching"):
        process_mgr.kill_process(name=DEAD)
    assert reused.poll() is None


def test_the_cpu_figure_still_comes_from_two_readings(child):
    row(child.pid)
    time.sleep(0.5)
    assert float(row(child.pid)[2]) > 0


def test_without_a_start_time_no_figure_is_measured_against_an_earlier_reading(reused, monkeypatch):
    """Windows refuses the start time of some processes: a reuse cannot be seen then."""
    def refused(self):
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "create_time", refused)
    process_mgr._last[reused.pid] = (None, process_mgr._last[reused.pid][1])
    assert float(row(reused.pid)[2]) == 0
    assert float(row(reused.pid)[2]) == 0


def test_a_start_time_of_zero_is_a_known_one(child, monkeypatch):
    """Windows gives 0 for PID 0 and can give it for PID 4 (System); nothing else ever gets those PIDs."""
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: 0.0)
    row(child.pid)
    time.sleep(0.5)
    assert float(row(child.pid)[2]) > 0


def test_a_reused_pid_gets_its_cpu_figure_later(reused):
    assert float(row(reused.pid)[2]) == 0  # never one measured against the dead program
    row(reused.pid)
    time.sleep(0.5)
    assert float(row(reused.pid)[2]) > 0
