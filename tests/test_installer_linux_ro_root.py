"""install-linux.sh on a read-only root (#174): it opens a write window for its own file changes and
always closes it.

The box's `mount` and `findmnt` are fakes that share one root state (tests/fake_linux_tools.py):
`remount,ro` is refused while a live process has a deleted file of the box in use, as the kernel
refuses it, and every path written while the root reads ro is reported. The same promises on a REAL
read-only mount: tests_ro_root/.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fake_linux_tools import NATIVE, end_agent, start_agent
from linux_installer_harness import (
    CB_VERSION,
    K_CONFIG,
    K_ENV,
    K_UNIT,
    LEGACY_VERSION,
    SOURCE_VERSION,
    LinuxBox,
    builds,
    linux_box,
    output,
    restarted,
)

NEXT = ("def5678", "0.7.0.dev33")
NOT_RO = "The root filesystem is NOT read-only after this run's write window"


@pytest.fixture
def make_box(tmp_path):
    """Boxes whose agent is a real process that maps a library of its build."""
    made = []

    def make(layout: str = "fresh", **options) -> LinuxBox:
        box = linux_box(tmp_path, **options)
        box.configure(hold_build=True)
        made.append(box)
        if layout == "legacy":
            box.install_legacy(K_UNIT)
        elif layout == "camera-box":
            box.install_camera_box(K_ENV, mode="headless")
        elif layout == "ours":
            result = box.run()
            assert result.returncode == 0, output(result)
            box.add_source("main", *NEXT)
        box.make_root_read_only()
        return box

    yield make
    for box in made:
        box.agents_die()


def installed(box: LinuxBox) -> str:
    return box.state()["service"]["version"]


def assert_closed(box: LinuxBox, *, opened: bool = True) -> None:
    assert bool(box.mounts()) == opened, "a run that never opened a window proves nothing here"
    assert box.root_mode() == "ro"
    assert not box.window_mark.exists()
    assert box.written_while_ro() == []


class TestAnInstall:
    @pytest.mark.parametrize("layout", ["fresh", "legacy", "camera-box", "ours"])
    def test_it_succeeds_and_the_root_is_read_only_again(self, make_box, layout: str) -> None:
        box = make_box(layout)
        result = box.run()
        assert result.returncode == 0, output(result)
        assert box.state()["active"]
        assert installed(box) == (NEXT[1] if layout == "ours" else SOURCE_VERSION)
        assert_closed(box)
        assert builds(box) == [box.venv_target()], "the old build was not pruned"
        assert box.sudoers_file.exists() and box.updater_timer.exists()

    def test_only_file_writes_happen_inside_the_window(self, make_box) -> None:
        box = make_box("ours")
        result = box.run()
        assert result.returncode == 0, output(result)
        inside, outside = box.by_root_mode()
        records = box.argvs()
        closes = [i for i, argv in enumerate(records) if argv[0] == "mount" and argv[2] == "remount,ro"]
        assert closes and all(records[i - 1] == ["sync", "-f", "/"] for i in closes)
        assert {a[0] for a in inside} & {"curl", "ss", "apt-get", "git", "tar"} == set()
        verbs = {tuple(a[1:3]) for a in inside if a[0] == "systemctl"}
        assert not {v[0] for v in verbs} & {"start", "restart"} and not any("--now" in v for v in verbs), verbs
        assert ["systemctl", "restart", "remoteos-mcp"] in outside
        assert ["systemctl", "start", "remoteos-mcp-updater.timer"] in outside
        assert [a for a in outside if a[0] == "curl"], "the download and the proof"

    def test_the_network_is_used_before_the_window_and_the_build_is_offline(self, make_box) -> None:
        box = make_box()
        result = box.run()
        assert result.returncode == 0, output(result)
        calls = [(c["argv"][0], c["root"]) for c in box.venv_pip()]
        assert calls == [("wheel", "ro"), ("install", "rw")]
        install = box.venv_installs()[0]["argv"]
        assert "--no-index" in install and "--no-deps" in install, install

    def test_a_second_run_with_nothing_new_leaves_it_running_and_read_only(self, make_box) -> None:
        box = make_box()
        assert box.run().returncode == 0
        starts = box.state()["starts"] + box.state()["restarts"]
        result = box.run()
        assert result.returncode == 0, output(result)
        assert box.state()["starts"] + box.state()["restarts"] == starts
        assert_closed(box)

    def test_enable_only_starts_nothing_and_keeps_the_build_the_agent_runs_from(self, make_box) -> None:
        box = make_box("ours")
        old = box.venv_target()
        result = box.run(REMOTEOS_MCP_POLICY="enable-only")
        assert result.returncode == 0, output(result)
        assert not restarted(box)
        assert (old / NATIVE).exists() and "a running process uses it" in output(result)
        assert_closed(box)

        result = box.run()  # the agent is restarted: nothing holds the old build any more
        assert result.returncode == 0, output(result)
        assert installed(box) == NEXT[1]
        assert builds(box) == [box.venv_target()]
        assert_closed(box)


class TestTheBuildALiveProcessUses:
    @pytest.mark.parametrize("read_only", [True, False], ids=["ro-root", "rw-root"])
    def test_it_waits_for_the_next_run(self, make_box, read_only: bool) -> None:
        """Another process than the agent: the updater that started the run."""
        box = make_box("ours")
        if not read_only:
            Path(box.cfg()["root_mode"]).write_text("rw")
        old = box.venv_target()
        updater = start_agent(old / NATIVE)
        try:
            result = box.run()
            assert result.returncode == 0, output(result)
            assert installed(box) == NEXT[1]
            assert (old / NATIVE).exists()
        finally:
            end_agent(updater)
        assert box.run().returncode == 0
        assert not old.exists()

    @pytest.mark.parametrize("how", ["open", "directory"])
    def test_an_open_file_or_a_working_directory_counts_too(self, make_box, how: str) -> None:
        box = make_box("ours")
        old = box.venv_target()
        code = "import sys, time; f = len(sys.argv) > 1 and open(sys.argv[1]); print(flush=True); time.sleep(600)"
        argv = [sys.executable, "-c", code] + ([str(old / "pyvenv.cfg")] if how == "open" else [])
        user = subprocess.Popen(argv, cwd=old if how == "directory" else None, stdout=subprocess.PIPE)
        try:
            assert user.stdout.readline()
            result = box.run()
            assert result.returncode == 0, output(result)
            assert old.exists()
            assert_closed(box)
        finally:
            user.kill()
            user.wait()


class TestARootThatIsNotReadOnly:
    def test_a_rw_root_is_never_remounted(self, tmp_path: Path) -> None:
        box = linux_box(tmp_path)
        result = box.run()
        assert result.returncode == 0, output(result)
        assert box.mounts() == []
        assert box.root_mode() == "rw"

    @pytest.mark.parametrize("options,code", [("rw,relatime,lowerdir=/ro,upperdir=/u", 0), ("ro,relatime", 1)])
    def test_an_overlay_root_is_never_remounted(self, tmp_path: Path, options: str, code: int) -> None:
        box = linux_box(tmp_path)
        box.shim("findmnt", f'case "$*" in *FSTYPE*) echo overlay ;; *) echo "{options}" ;; esac\n')
        before = box.snapshot()
        result = box.run()
        assert result.returncode == code, output(result)
        assert box.mounts() == []
        if code:
            assert "overlay" in output(result) and "nothing was changed" in output(result)
            assert box.snapshot() == before


# The phase of the run that fails -> what the box's fakes are told.
FAILURES = {
    "the download": {"fetch_fail": True},
    "the wheels": {"venv_pip": {"wheel_fail": True}},
    "the offline install": {"venv_pip": {"install_fail": True}},
    "the import check": {"venv_pip": {"install_broken": True}},
    "enabling the unit": {"service": {"enable_fails": True}},
    "the start": {"service": {"start_fails": True, "only_version": NEXT[1]}},
    "the proof": {"service": {"serve_version": "0.0.1", "only_version": NEXT[1]}},
    "authentication off": {"service": {"unauth_code": 200, "only_version": NEXT[1]}},
}


class TestAFailedRun:
    @pytest.mark.parametrize("phase", FAILURES)
    def test_it_closes_the_window_and_the_previous_version_runs(self, make_box, phase: str) -> None:
        box = make_box("ours")
        old = box.venv_target()
        box.configure(**FAILURES[phase])
        result = box.run()
        assert result.returncode == 1, output(result)
        assert_closed(box, opened=phase not in ("the download", "the wheels"))
        assert box.state()["active"] and installed(box) == SOURCE_VERSION
        assert box.venv_target() == old and builds(box) == [old]

    @pytest.mark.parametrize("phase,why", [("the download", "Could not download"), ("the wheels", "pip wheel failed")])
    def test_what_fails_on_the_network_opens_no_window(self, make_box, phase: str, why: str) -> None:
        box = make_box("ours")
        box.configure(**FAILURES[phase])
        result = box.run()
        assert result.returncode == 1 and why in output(result), output(result)
        assert box.mounts() == []

    def test_a_fresh_box_whose_agent_does_not_start_is_stopped_disabled_and_read_only(self, make_box) -> None:
        box = make_box()
        box.configure(service={"start_fails": True})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert not box.state()["active"] and not box.state()["enabled"]
        assert_closed(box)

    def test_the_new_agent_is_stopped_before_its_build_is_deleted(self, make_box) -> None:
        """It answers with a wrong version but it runs, from the build the rollback removes."""
        box = make_box("ours")
        box.configure(**FAILURES["the proof"])
        result = box.run()
        assert result.returncode == 1, output(result)
        assert NOT_RO not in output(result)
        verbs = [a[0] for a in box.calls("systemctl") if a[0] in ("stop", "restart")]
        assert verbs == ["restart", "stop", "restart"]

    def test_a_step_after_the_proof_that_fails_keeps_the_new_install(self, make_box) -> None:
        box = make_box("ours")
        box.sudoers_file.unlink()
        box.make_root_read_only()
        box.shim("install", "exit 1\n")
        result = box.run()
        assert result.returncode == 1, output(result)
        assert installed(box) == NEXT[1]
        assert_closed(box)


# A line of the installer after which the signal comes -> the version that runs in the end.
SIGNALS = {
    "WINDOW=1  # before the remount: a signal in between must close it": SOURCE_VERSION,
    'chmod 755 "$NEW_BUILD"': SOURCE_VERSION,
    'mkdir -p "$CONFIG_DIR"': SOURCE_VERSION,
    'mv -Tf "$link.tmp" "$link"': SOURCE_VERSION,
    'systemctl daemon-reload': SOURCE_VERSION,
    "RESTARTED=1": SOURCE_VERSION,
    "tmp=$WRITE_TMP": SOURCE_VERSION,  # a copy of a key file, next to it
    'keep=$(readlink -f "$VENV_LINK" 2>/dev/null || true)': NEXT[1],
    "install_sudoers": NEXT[1],
}


class TestASignal:
    @pytest.mark.parametrize("line", SIGNALS)
    def test_it_closes_the_window(self, make_box, line: str) -> None:
        box = make_box("ours")
        box.inject_after(line, "kill -TERM $$")
        result = box.run()
        assert result.returncode == 1, output(result)
        assert_closed(box)
        assert box.state()["active"] and installed(box) == SIGNALS[line]

    @pytest.mark.parametrize("name", ["HUP", "INT"])
    def test_a_lost_session_or_ctrl_c_too(self, make_box, name: str) -> None:
        box = make_box("ours")
        box.inject_after('chmod 755 "$NEW_BUILD"', f"kill -{name} $$")
        assert box.run().returncode == 1
        assert_closed(box)
        assert builds(box) == [box.venv_target()]

    @pytest.mark.parametrize("marker,version", [("Building a fresh venv", SOURCE_VERSION),
                                                ("Health check OK", NEXT[1])])
    def test_a_lost_console_too(self, make_box, tmp_path: Path, marker: str, version: str) -> None:
        """No signal, only a write that fails: with SIGPIPE at its default bash would die with the
        window open."""
        box = make_box("ours")
        lines = [line.strip() for line in box.script.read_text().splitlines()]
        [printed] = [line for line in lines if line.startswith(f'say "{marker}')]
        box.inject_after(printed, f"while [[ ! -e {tmp_path}/gone ]]; do sleep 0.1; done")
        assert box.run_and_drop_console(marker, tmp_path / "gone") != 0
        assert_closed(box)
        assert installed(box) == version


class TestAWindowThatDoesNotClose:
    def test_a_remount_that_only_claims_to_work_fails_the_run(self, make_box) -> None:
        """mount exits 0 and the root still reads rw: the read-back decides."""
        box = make_box("ours")
        box.configure(root={"lie": True})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert NOT_RO in output(result)
        assert not restarted(box) and installed(box) == SOURCE_VERSION
        assert box.window_mark.exists()

    def test_the_agent_is_not_started_when_the_switch_s_window_stays_open(self, make_box) -> None:
        box = make_box("ours")
        box.configure(root={"refuse_ro": [2, 3, 4]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert "the agent runs as before" in output(result)
        assert not restarted(box)
        assert box.state()["active"] and installed(box) == SOURCE_VERSION
        assert f"/{box.venv_target().name}/" in str(box.venv_link.resolve() / "x"), "the files are the old ones again"

    def test_a_switch_whose_rollback_closes_the_window_restarts_the_old_agent(self, make_box) -> None:
        box = make_box("ours")
        box.configure(root={"refuse_ro": [2]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert NOT_RO in output(result) and "Rolled back" in output(result)
        assert installed(box) == SOURCE_VERSION
        assert_closed(box)

    def test_a_rollback_whose_window_closes_at_the_last_try_starts_the_old_agent(self, make_box) -> None:
        """Busy once: at the end of the run the root is ro again, so the box must not stay without its agent."""
        box = make_box("ours")
        box.configure(**FAILURES["the proof"], root={"refuse_ro": [3]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert box.state()["active"] and installed(box) == SOURCE_VERSION
        assert "was not started" not in output(result) and "runs again and proved itself" in output(result)
        assert_closed(box)

    def test_a_rollback_whose_window_stays_open_starts_nothing(self, make_box) -> None:
        box = make_box("ours")
        box.configure(**FAILURES["the proof"], root={"refuse_ro": [3, 4]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert "is stopped and was not started" in output(result)
        assert not box.state()["active"] and box.state()["enabled"]
        verbs = [a[0] for a in box.calls("systemctl") if a[0] in ("start", "stop", "restart")]
        assert verbs == ["restart", "stop"]

    def test_the_last_window_fails_the_run_but_not_the_install(self, make_box) -> None:
        box = make_box("ours")
        box.configure(root={"refuse_ro": [3]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert NOT_RO in output(result) and "SETUP COMPLETE" not in output(result)
        assert installed(box) == NEXT[1]
        assert_closed(box)  # the last try, at the end of the run
        assert ["start", "remoteos-mcp-updater.timer"] in box.calls("systemctl")

    def test_a_rollback_that_cannot_write_says_what_a_boot_starts(self, make_box) -> None:
        """The new version failed its proof, its files stay: stopped, but a boot runs it."""
        box = make_box("ours")
        box.configure(**FAILURES["the proof"], root={"refuse_rw": [3]})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert not box.state()["active"] and box.state()["enabled"] and installed(box) == NEXT[1]
        assert "the failed new install is still in place, a boot starts it" in output(result)
        assert_closed(box)

    def test_a_switch_that_wrote_nothing_does_not_claim_a_new_install(self, make_box) -> None:
        """The build's window opened, the switch's and the undo's did not: a boot starts the old version."""
        box = make_box("ours")
        old = box.venv_target()
        box.configure(root={"refuse_rw": [2, 3]})
        result = box.run(REMOTEOS_MCP_POLICY="enable-only")
        assert result.returncode == 1, output(result)
        assert box.venv_target() == old and box.state()["active"] and not restarted(box)
        assert "still in place" not in output(result)
        assert_closed(box)

    def test_a_root_somebody_else_closed_is_opened_again_for_the_rollback(self, make_box) -> None:
        """camera-box's own window ends while ours is open: the flag says open, the root says ro."""
        box = make_box("ours")
        old = box.venv_target()
        box.configure(service={"enable_fails": True})
        box.inject_after('write_if_changed "$UNIT_PATH" 644 "unit" <<<"$(unit_text)"', "mount -o remount,ro /")
        result = box.run()
        assert result.returncode == 1, output(result)
        assert box.venv_target() == old and installed(box) == SOURCE_VERSION
        assert box.written_while_ro() == [] and box.root_mode() == "ro"

    def test_a_holder_with_a_broken_name_hides_nobody(self, make_box, tmp_path: Path) -> None:
        """The kernel cuts a name at 15 bytes, in the middle of a letter too."""
        code = ("import ctypes, time; ctypes.CDLL(None).prctl(15, b'bad\\xc3', 0, 0, 0); print(flush=True); "
                "time.sleep(600)")
        broken = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        try:
            assert broken.stdout.readline()
            part = (Path(__file__).resolve().parent.parent / "installers/install-linux/35-window.sh").read_text()
            held = tmp_path / "held.log"
            done = subprocess.run(["bash", "-c", f"{part}\nexec 5>'{held}'; window_holders", "x"],
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0
            if held.stat().st_dev == Path("/").stat().st_dev:
                assert f"writes to {held}" in done.stdout
            else:  # /tmp is a filesystem of its own here: at least the scan went through
                assert "[" in done.stdout or "no process was found" in done.stdout
        finally:
            broken.kill()
            broken.wait()

    def test_the_next_run_closes_what_a_killed_run_left_open(self, make_box) -> None:
        box = make_box("ours")
        box.inject_after('chmod 755 "$NEW_BUILD"', "kill -KILL $$")
        assert box.run().returncode == -9
        assert box.root_mode() == "rw" and box.window_mark.exists()

        box.uninject()
        result = box.run()
        assert result.returncode == 0, output(result)
        assert installed(box) == NEXT[1]
        assert_closed(box)
        assert builds(box) == [box.venv_target()]


class TestAWindowThatDoesNotOpen:
    def test_nothing_is_changed(self, make_box) -> None:
        box = make_box("ours")
        before = box.snapshot()
        box.configure(root={"refuse_rw": True})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert "could not be made writable" in output(result) and "write-protected" in output(result)
        assert box.snapshot() == before
        assert not restarted(box)
        assert_closed(box)

    def test_an_agent_that_could_only_be_stopped_is_not_called_disabled(self, make_box) -> None:
        """Nothing to build, nothing proven runs (it hangs): the run stops it, and a boot starts it again."""
        box = make_box()
        assert box.run().returncode == 0
        box.make_root_read_only()
        box.hang()
        box.configure(root={"refuse_rw": True})
        result = box.run()
        assert result.returncode == 1, output(result)
        assert "could not be disabled, so a boot starts it again" in output(result)
        assert "stopped and disabled" not in output(result)
        assert ["disable", "remoteos-mcp"] not in box.calls("systemctl")

    def test_an_enable_only_run_on_a_fresh_box_does_not_claim_it_either(self, make_box) -> None:
        """The build's window opened, the switch's (and the undo's) did not."""
        box = make_box()
        box.configure(root={"refuse_rw": [2, 3]})
        result = box.run(REMOTEOS_MCP_POLICY="enable-only")
        assert result.returncode == 1, output(result)
        assert "is disabled" not in output(result) and "could not be disabled" in output(result)
        assert ["disable", "remoteos-mcp"] not in box.calls("systemctl")
        assert_closed(box)


class TestNoPackageManager:
    """What is missing ends the run by name, before the window."""

    def _refused(self, box: LinuxBox, *names: str, **env: str) -> None:
        before = box.snapshot()
        result = box.run(**env)
        assert result.returncode == 1, output(result)
        for name in (*names, "nothing was changed"):
            assert name in output(result), output(result)
        assert box.calls("apt-get") == [] and box.mounts() == []
        assert box.snapshot() == before

    def test_a_missing_desktop_package(self, make_box) -> None:
        box = make_box(graphical=True)
        box.shim("dpkg-query", 'case "$*" in *ffmpeg*|*scrot*) exit 1 ;; *) echo installed ;; esac\n')
        self._refused(box, "missing desktop packages: scrot ffmpeg.")

    def test_a_desktop_box_with_all_of_them_is_installed(self, make_box) -> None:
        box = make_box(graphical=True)
        result = box.run()
        assert result.returncode == 0, output(result)
        assert box.calls("apt-get") == []
        assert_closed(box)

    def test_a_missing_python(self, make_box) -> None:
        box = make_box()
        box.shim("python3", 'echo "Python 3.10.1"\n')
        # the other names pick_python tries are the test machine's own
        box.script.write_text(box.script.read_text().replace(
            "for cmd in python3 python /usr/bin/python3 /usr/local/bin/python3; do", "for cmd in python3; do"))
        self._refused(box, "Python 3.11+ is missing")

    def test_a_missing_python3_venv(self, make_box) -> None:
        box = make_box()
        box.configure(venv_fail=True)
        self._refused(box, "python3-venv is missing")

    def test_a_missing_ssh_server_when_the_box_enrolls(self, make_box) -> None:
        box = make_box()
        (box.shims / "sshd").unlink()
        box.env["PATH"] = f"{box.shims}:/usr/bin:/bin"  # no real sshd
        self._refused(box, "OpenSSH server is missing", REMOTEOS_ENROLL="https://x.example/Tok/",
                      REMOTEOS_ENROLL_SSH_KEY="ssh-ed25519 AAAAFake dev1")


def test_enrollment_posts_outside_the_window_and_starts_ssh_after_it(make_box) -> None:
    box = make_box()
    result = box.run(REMOTEOS_ENROLL="https://x.example/Tok/", REMOTEOS_ENROLL_SSH_KEY="ssh-ed25519 AAAAFake dev1")
    assert result.returncode == 0, output(result)
    inside, outside = box.by_root_mode()
    assert ["systemctl", "enable", "ssh"] in inside
    assert ["systemctl", "start", "ssh"] in outside
    assert not [a for a in inside if a[0] == "curl"]
    assert (box.root / "home/testuser/.ssh/authorized_keys").read_text() == "ssh-ed25519 AAAAFake dev1\n"
    assert_closed(box)


def test_the_uninstaller_refuses_a_read_only_root_before_it_stops_the_agent(make_box) -> None:
    box = make_box("ours")
    before = box.snapshot()
    result = box.run(script=box.uninstaller())
    assert result.returncode == 1, output(result)
    assert "read-only" in output(result) and "nothing was changed" in output(result)
    assert box.calls("systemctl") == [] and box.state()["active"]
    assert box.snapshot() == before


def test_the_uninstaller_says_that_a_killed_run_left_the_root_writable(make_box) -> None:
    box = make_box("ours")
    Path(box.cfg()["root_mode"]).write_text("rw")
    box.window_mark.touch()
    result = box.run(script=box.uninstaller())
    assert result.returncode == 0, output(result)
    assert "mount -o remount,ro /" in output(result)


def test_the_key_survives_a_switch_through_the_window(make_box) -> None:
    box = make_box("legacy")
    assert box.run().returncode == 0
    assert box.config_key() == box.env_file_key() == K_UNIT
    assert K_CONFIG not in json.dumps(box.state())
    assert installed(box) == SOURCE_VERSION != LEGACY_VERSION != CB_VERSION


def test_nothing_but_the_window_part_mounts() -> None:
    parts = Path(__file__).resolve().parent.parent / "installers" / "install-linux"
    code = {p.name: [line for line in p.read_text().splitlines() if not line.lstrip().startswith("#")]
            for p in parts.glob("*.sh")}
    assert [name for name in sorted(code) if any("mount -o" in line for line in code[name])] == ["35-window.sh"]


def small_tmp(box: LinuxBox, free_mb: dict[str, int]) -> dict[str, Path]:
    """The box's temporary directories with the free space `df` reports for each, and no TMPDIR."""
    dirs = {name: box.root / "work" / name for name in free_mb}
    cases = ""
    for name, path in dirs.items():
        path.mkdir(parents=True)
        row = f"tmpfs 512 1 {free_mb[name]} 1% x"
        cases += f'*" {path}"*) echo "Filesystem 1M-blocks Used Available"; echo "{row}" ;;\n'
    box.shim("df", f'case " $*" in\n{cases}*) exit 1 ;;\nesac\n')
    script = box.script.read_text()
    line = "WORK_ROOTS=(/tmp /var/tmp /var/cache)"
    assert line in script
    box.script.write_text(script.replace(line, f"WORK_ROOTS=({' '.join(map(str, dirs.values()))})"))
    del box.env["TMPDIR"]
    return dirs


def test_the_work_directory_goes_where_there_is_room(make_box):
    """A cam's /tmp is a 100 MB tmpfs: the wheels did not fit there, and every update would have failed.
    The first directory with room wins, and what a killed run left there goes."""
    box = make_box("camera-box")
    dirs = small_tmp(box, {"tmp": 75, "var-tmp": 120, "var-cache": 512})
    (dirs["var-tmp"] / "remoteos-install.killed" / "prev").mkdir(parents=True)
    (dirs["var-tmp"] / "tmp.of-someone-else").mkdir()
    box.inject_after('echo "  [3/6] Downloading the source..."', 'echo "WORK_DIR=$WORK_DIR"')
    result = box.run()
    assert result.returncode == 0, output(result)
    assert f"WORK_DIR={dirs['var-tmp']}/remoteos-install." in result.stdout
    assert [[p.name for p in path.iterdir()] for path in dirs.values()] == [[], ["tmp.of-someone-else"], []]


def test_a_directory_that_is_missing_is_passed_over(make_box):
    box = make_box("camera-box")
    dirs = small_tmp(box, {"tmp": 512, "var-tmp": 512})
    dirs["tmp"].rmdir()
    box.inject_after('echo "  [3/6] Downloading the source..."', 'echo "WORK_DIR=$WORK_DIR"')
    result = box.run()
    assert result.returncode == 0, output(result)
    assert f"WORK_DIR={dirs['var-tmp']}/" in result.stdout


def test_the_callers_tmpdir_wins(make_box):
    box = make_box("camera-box")
    small_tmp(box, {"tmp": 512})
    own = box.root / "own"
    own.mkdir()
    box.inject_after('echo "  [3/6] Downloading the source..."', 'echo "WORK_DIR=$WORK_DIR"')
    result = box.run(TMPDIR=str(own))
    assert result.returncode == 0, output(result)
    assert f"WORK_DIR={own}/" in result.stdout

    result = box.run(TMPDIR=str(box.root / "missing"))
    assert result.returncode == 1
    assert "is not writable — nothing was changed on this box" in output(result)


def test_no_room_anywhere_changes_nothing_and_says_what_is_needed(make_box):
    box = make_box("camera-box")
    small_tmp(box, {"tmp": 75, "var-tmp": 50, "var-cache": 119})
    before = box.snapshot()
    result = box.run()
    assert result.returncode == 1
    assert "120 MB" in output(result) and "nothing was changed on this box" in output(result)
    assert box.snapshot() == before
    assert not restarted(box)
