"""A reused PID on real Windows (#222): psutil's kept object answers with the name it remembers, our list does not."""

from __future__ import annotations

import subprocess
import sys

import psutil

from remoteos import process_mgr

DEAD = "zz-dead-program.exe"


def test_the_list_has_the_name_of_the_program_that_has_the_pid_now():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        kept = psutil.Process(child.pid)
        kept._ident, kept._name = (child.pid, kept.create_time() - 1000.0), DEAD
        psutil._pmap[child.pid] = kept
        process_mgr._last[child.pid] = (kept._ident[1], kept)
        assert kept.name() == DEAD, "Windows' name() no longer remembers: psutil changed"
        listed = process_mgr.list_processes(limit=100_000)
        assert DEAD not in listed
        [row] = [line.split() for line in listed.splitlines() if line.split()[0] == str(child.pid)]
        assert row[1].lower() == psutil.Process(child.pid).name().lower()
    finally:
        psutil._pmap.pop(child.pid, None)
        process_mgr._last.pop(child.pid, None)
        child.kill()
        child.wait(10)
