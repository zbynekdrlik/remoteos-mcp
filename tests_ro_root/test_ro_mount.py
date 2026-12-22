"""install-linux.sh and the updater's record on a REAL read-only `/` (#174), run by run.sh.

Nothing about the mount is faked: `/` is a tmpfs that `mount -o remount,…` really remounts, and the
kernel itself refuses to make it read-only while a deleted file is still in use. The box is the one
of tests/linux_installer_harness.py, its installed files under /box on that root; systemd, GitHub
and pip stay fakes. The agent is a real process that maps a library of its build.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fake_linux_tools import NATIVE, end_agent, start_agent
from linux_installer_harness import SOURCE_VERSION, LinuxBox, builds, linux_box, output

from remoteos import ro_window, updater

NEXT = ("def5678", "0.7.0.dev33")
NOT_RO = "The root filesystem is NOT read-only after this run's write window"


def remount(mode: str) -> subprocess.CompletedProcess:
    return subprocess.run(["mount", "-o", f"remount,{mode}", "/"], capture_output=True, text=True, timeout=60)


def root_mode() -> str:
    return "ro" if os.statvfs("/").f_flag & os.ST_RDONLY else "rw"


@pytest.fixture(autouse=True)
def a_private_tmpfs_root():
    """Refuse to run on a machine's own root."""
    fstype = subprocess.run(["findmnt", "-no", "FSTYPE", "/"], capture_output=True, text=True, check=True)
    assert fstype.stdout.strip() == "tmpfs" and Path("/box").is_dir(), "run these tests with tests_ro_root/run.sh"
    yield
    done = remount("rw")
    assert done.returncode == 0, done.stderr


@pytest.fixture
def box(tmp_path):
    """An installed box on a read-only root, with a newer release waiting."""
    box = linux_box(tmp_path, disk=Path(tempfile.mkdtemp(dir="/box")))
    for tool in ("mount", "findmnt", "sync"):
        box.shim(tool, f'exec /usr/bin/{tool} "$@"\n')
    box.configure(hold_build=True, real_root=True)
    result = box.run()
    assert result.returncode == 0, output(result)
    assert box.mounts() == [] and root_mode() == "rw"  # a rw root is not remounted
    box.add_source("main", *NEXT)
    done = remount("ro")
    assert done.returncode == 0, done.stderr
    yield box
    box.agents_die()


def installed(box: LinuxBox) -> str:
    return box.state()["service"]["version"]


def test_the_root_is_really_read_only_and_a_deleted_file_in_use_keeps_it_writable(box):
    """What the other tests stand on."""
    with pytest.raises(OSError) as refused:
        (box.config_dir / "x").write_text("")
    assert refused.value.errno == errno.EROFS
    assert remount("rw").returncode == 0
    path = Path("/box/in-use")
    path.write_text("x")
    with path.open():
        path.unlink()
        busy = remount("ro")
        assert busy.returncode != 0 and "busy" in busy.stderr, busy
        assert root_mode() == "rw"
    assert remount("ro").returncode == 0


def test_an_update_ends_read_only_with_the_old_build_gone(box):
    old = box.venv_target()
    result = box.run()
    assert result.returncode == 0, output(result)
    assert root_mode() == "ro"
    assert installed(box) == NEXT[1]
    assert not old.exists() and builds(box) == [box.venv_target()]


def test_a_build_a_live_process_uses_is_kept_until_the_next_run(box):
    old = box.venv_target()
    updater_process = start_agent(old / NATIVE)
    try:
        result = box.run()
        assert result.returncode == 0, output(result)
        assert root_mode() == "ro"
        assert (old / NATIVE).exists()
    finally:
        end_agent(updater_process)
    result = box.run()
    assert result.returncode == 0, output(result)
    assert root_mode() == "ro" and not old.exists()


@pytest.mark.parametrize("fakes", [{"venv_pip": {"install_fail": True}}, {"service": {"enable_fails": True}},
                                   {"service": {"serve_version": "0.0.1", "only_version": NEXT[1]}}],
                         ids=["build", "switch", "proof"])
def test_a_failed_run_ends_read_only_on_the_old_version(box, fakes):
    old = box.venv_target()
    box.configure(**fakes)
    result = box.run()
    assert result.returncode == 1, output(result)
    assert NOT_RO not in output(result)
    assert root_mode() == "ro"
    assert box.state()["active"] and installed(box) == SOURCE_VERSION
    assert box.venv_target() == old and builds(box) == [old]


@pytest.mark.parametrize("line", ['chmod 755 "$NEW_BUILD"', 'mv -Tf "$link.tmp" "$link"', "install_sudoers"])
def test_a_signal_inside_a_window_closes_it(box, line):
    box.inject_after(line, "kill -TERM $$")
    result = box.run()
    assert result.returncode == 1, output(result)
    assert root_mode() == "ro"
    assert box.state()["active"]


def test_a_root_somebody_else_closed_is_opened_again_for_the_rollback(box):
    """camera-box's own window ends inside ours: the rollback's writes would fail with EROFS."""
    old = box.venv_target()
    box.configure(service={"enable_fails": True})
    box.inject_after('write_if_changed "$UNIT_PATH" 644 "unit" <<<"$(unit_text)"', "mount -o remount,ro /")
    result = box.run()
    assert result.returncode == 1, output(result)
    assert root_mode() == "ro"
    assert box.venv_target() == old and installed(box) == SOURCE_VERSION


def test_a_writer_keeps_the_root_writable_and_the_run_fails_naming_it(box, tmp_path):
    """Another program writes to / while the window is open: no agent is started, and it is named."""
    writer = tmp_path / "writer.pid"
    starts = (box.state()["starts"], box.state()["restarts"])
    # without the run's own pipe (also its fd 3 and 4): box.run would wait for the sleep
    box.inject_after('chmod 755 "$NEW_BUILD"',
                     f"sleep 600 >/dev/null 2>&1 3>&- 4>&- 9>&- 5>/box/somebody-s.log & echo $! >{writer}")
    result = box.run()
    try:
        assert result.returncode == 1, output(result)
        assert NOT_RO in output(result)
        assert f"sleep[{writer.read_text().strip()}] writes to /box/somebody-s.log" in output(result)
        assert (box.state()["starts"], box.state()["restarts"]) == starts
        assert installed(box) == SOURCE_VERSION and root_mode() == "rw"
        assert box.window_mark.exists()
    finally:
        os.kill(int(writer.read_text()), signal.SIGKILL)

    box.uninject()
    result = box.run()
    assert result.returncode == 0, output(result)
    assert root_mode() == "ro" and installed(box) == NEXT[1] and not box.window_mark.exists()


class TestTheUpdaterSRecord:
    @pytest.fixture
    def state(self):
        path = Path(tempfile.mkdtemp(dir="/box")) / updater.STATE_NAME
        assert remount("ro").returncode == 0
        return path

    def test_it_is_written_and_the_root_is_read_only_again(self, state):
        updater._record_attempts(state, "v1", 1)
        assert root_mode() == "ro"
        assert updater.attempts_at(state, "v1") == 1
        assert not Path(ro_window.WINDOW_MARK).exists()

    def test_a_root_that_stays_writable_fails_by_name_and_the_next_record_closes_it(self, state):
        assert remount("rw").returncode == 0
        busy = Path("/box/in-use")
        busy.write_text("x")
        assert remount("ro").returncode == 0
        with busy.open():
            with pytest.raises(ro_window.WindowError, match="NOT read-only.*busy"):
                with ro_window.write_window():
                    busy.unlink()
            assert root_mode() == "rw" and ro_window.root_is_read_only()
        updater._record_attempts(state, "v1", 2)
        assert root_mode() == "ro"

    def test_a_stop_of_the_updater_waits_for_the_window_to_close(self, state):
        code = (
            "import os, signal, sys\n"
            "from remoteos import ro_window\n"
            "with ro_window.write_window():\n"
            "    os.kill(os.getpid(), signal.SIGTERM)\n"
            "    open(sys.argv[1], 'w').write('written')\n"
        )
        done = subprocess.run([sys.executable, "-c", code, str(state)], timeout=60)
        assert done.returncode == -signal.SIGTERM
        assert state.read_text() == "written" and root_mode() == "ro"

    def test_it_waits_for_no_installer_that_runs(self, state):
        import fcntl

        with open(ro_window.LOCK_FILE, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with pytest.raises(ro_window.WindowError, match="an installer run holds"):
                updater._record_attempts(state, "v1", 1)
        assert root_mode() == "ro" and not state.exists()
