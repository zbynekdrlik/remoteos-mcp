"""The priority class of what the server starts, on real Windows (#122).

Task Scheduler starts the server BelowNormal, and Windows hands that class down to every child. Here
the test process takes the server's place.
"""

from __future__ import annotations

import time
from pathlib import Path

import psutil
import pytest

from remoteos.platform.win import desktop
from remoteos.tools import shell


@pytest.fixture
def below_normal():
    """This process at BelowNormal, as Task Scheduler starts the server."""
    me = psutil.Process()
    before = me.nice()
    me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    yield
    me.nice(before)


def _text_of(path: Path, seconds: float) -> str:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and (text := path.read_text(encoding="ascii").strip()):
            return text
        time.sleep(0.2)
    raise AssertionError(f"{path.name} was not written within {seconds}s")


def test_a_launched_application_runs_normal_under_a_below_normal_server(below_normal, tmp_path):
    seen = tmp_path / "class.txt"
    script = f"(Get-Process -Id $PID).PriorityClass | Set-Content -Encoding ascii -LiteralPath '{seen}'"
    desktop.launch_app("powershell", f'-NoProfile -Command "{script}"')
    assert _text_of(seen, 60) == "Normal"


def test_a_shell_command_stays_below_normal(below_normal):
    # the agent yields to the programs the PC is there for; it also proves the fixture's inheritance
    assert shell.Shell("(Get-Process -Id $PID).PriorityClass") == "BelowNormal"
