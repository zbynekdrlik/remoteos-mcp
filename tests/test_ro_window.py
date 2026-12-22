"""The updater's own write window on a read-only root, and SelfUpgrade's log there (#174).

`mount` is a fake that edits the mountinfo file the module reads. The real remount: tests_ro_root/.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import pytest

from remoteos import ro_window, selfupgrade, updater
from remoteos.release_channel import Release

NOW = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
OTHER = "25 1 0:5 / /dev rw,nosuid - devtmpfs udev rw\n"


class Root:
    """A box whose `/` is mounted as `mode`."""

    WORKS = "{{ echo \"$2\" >>{calls}; sed -i \"/ - {fstype} /s/ r[ow],/ ${{2#remount,}},/\" {info}; }}"

    def __init__(self, tmp_path: Path, monkeypatch, mode: str, fstype: str = "ext4"):
        self.mountinfo, self.calls = tmp_path / "mountinfo", tmp_path / "mount.calls"
        self.mark, self.lock = tmp_path / "window", tmp_path / "lock"
        self.state = tmp_path / "etc" / updater.STATE_NAME
        self.state.parent.mkdir()
        self.fstype = fstype
        self.set(mode)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        self.mount = bin_dir / "mount"
        self.busy(False)
        (bin_dir / "sync").write_text(f"#!/bin/bash\necho sync >>{self.calls}\n")
        (bin_dir / "sync").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
        monkeypatch.setattr(ro_window, "MOUNTINFO", str(self.mountinfo))
        monkeypatch.setattr(ro_window, "WINDOW_MARK", str(self.mark))
        monkeypatch.setattr(ro_window, "LOCK_FILE", str(self.lock))

    def set(self, mode: str) -> None:
        # per-mount options, then the filesystem's: a cam reads ro in the first
        root = f"24 1 8:2 / / {mode},relatime shared:1 - {self.fstype} /dev/sda2 rw,errors=x\n"
        self.mountinfo.write_text(root + OTHER)

    def busy(self, is_busy: bool) -> None:
        """Does something keep the root from going back to ro?"""
        self.mounts_as(('[[ "$2" == remount,ro ]] || ' if is_busy else "") + self.WORKS)

    def mounts_as(self, script: str) -> None:
        text = script.format(calls=self.calls, info=self.mountinfo, fstype=self.fstype)
        self.mount.write_text(f"#!/bin/bash\n{text}\n")
        self.mount.chmod(0o755)

    @property
    def mode(self) -> str:
        return self.mountinfo.read_text().split()[5].split(",")[0]

    def remounts(self) -> list[str]:
        return [c for c in self.asked() if c != "sync"]

    def asked(self) -> list[str]:
        return self.calls.read_text().split() if self.calls.exists() else []


@pytest.fixture
def ro(tmp_path, monkeypatch):
    return Root(tmp_path, monkeypatch, "ro")


@pytest.mark.parametrize("fstype", ["ext4", "overlay"])
def test_a_rw_root_is_never_remounted(tmp_path, monkeypatch, fstype):
    root = Root(tmp_path, monkeypatch, "rw", fstype)
    updater._record_attempts(root.state, "v1", 1)
    assert updater.attempts_at(root.state, "v1") == 1
    assert root.remounts() == [] and not root.lock.exists()


def test_the_record_is_written_while_the_root_is_writable_only_for_it(ro):
    with ro_window.write_window():
        assert ro.mode == "rw" and ro.mark.exists()
    assert ro.asked() == ["remount,rw", "sync", "remount,ro"]
    assert ro.mode == "ro" and not ro.mark.exists()
    assert oct(ro.lock.stat().st_mode)[-3:] == "600"


def test_a_write_that_fails_closes_the_window(ro):
    with pytest.raises(OSError, match="disk full"):
        with ro_window.write_window():
            raise OSError("disk full")
    assert ro.mode == "ro" and not ro.mark.exists()


def test_a_read_only_overlay_is_never_remounted(tmp_path, monkeypatch):
    root = Root(tmp_path, monkeypatch, "ro", "overlay")
    with pytest.raises(ro_window.WindowError, match="overlay"):
        updater._record_attempts(root.state, "v1", 1)
    assert root.remounts() == [] and not root.state.exists()


def run_updater(root: Root, version: str = "0.7.0.dev50") -> tuple[int, list[str]]:
    started: list[str] = []

    def start(tag: str) -> str:
        assert root.mode == "ro", "the upgrade was started with the window open"
        started.append(tag)
        return "started"

    cgroup = root.state.with_name("cgroup")
    cgroup.write_text("0::/system.slice/remoteos-mcp-updater.service\n")
    code = updater.run(root.state.with_name("updater.json"), installed="0.7.0.dev42", now=lambda: NOW, start=start,
                       fetch=lambda: [Release(f"v{version}", NOW - dt.timedelta(days=20), False)],
                       cgroup_file=str(cgroup))
    return code, started


def test_the_updater_starts_an_upgrade_and_still_gives_up_after_two(ro):
    assert run_updater(ro) == (0, ["v0.7.0.dev50"])
    assert run_updater(ro) == (0, ["v0.7.0.dev50"])
    opened = len(ro.remounts())
    assert run_updater(ro) == (0, [])
    assert len(ro.remounts()) == opened, "nothing to write, no window"


@pytest.mark.parametrize("script,why", [
    ('[[ "$2" == remount,ro ]] || sed -i "s/ ro,/ rw,/" {info}', "NOT read-only"),  # exit 0, still rw
    ('[[ "$2" == remount,rw ]] && {{ echo "write-protected" >&2; exit 32; }}; exit 0', "write-protected"),
])
def test_a_window_that_fails_starts_no_upgrade_and_says_why(ro, caplog, script, why):
    ro.mounts_as(script)
    with caplog.at_level(logging.INFO):
        assert run_updater(ro) == (1, [])
    assert "cannot record the attempt" in caplog.text and why in caplog.text


def test_nights_with_a_busy_root_cost_no_try_and_the_window_is_closed_as_soon_as_it_can_be(ro, caplog):
    ro.busy(True)
    assert [run_updater(ro) for _ in range(4)] == [(1, [])] * 4
    assert "failed here" not in caplog.text and "NOT read-only" in caplog.text
    ro.busy(False)
    assert run_updater(ro) == (0, ["v0.7.0.dev50"])
    assert run_updater(ro) == (0, ["v0.7.0.dev50"])
    assert run_updater(ro) == (0, [])
    assert ro.mode == "ro" and not ro.mark.exists()


def test_an_up_to_date_box_closes_what_a_killed_installer_left_open(ro, caplog):
    ro.set("rw")
    ro.mark.touch()
    ro.busy(True)
    assert run_updater(ro, "0.7.0.dev42") == (1, [])
    assert "NOT read-only" in caplog.text
    ro.busy(False)
    assert run_updater(ro, "0.7.0.dev42") == (0, [])
    assert ro.mode == "ro" and not ro.mark.exists()


def test_the_window_of_a_running_installer_is_left_alone(ro):
    import fcntl

    ro.set("rw")
    ro.mark.touch()
    with ro.lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert run_updater(ro, "0.7.0.dev42") == (0, [])
    assert ro.mode == "rw" and ro.mark.exists() and ro.remounts() == []


def test_the_next_window_closes_one_a_killed_run_left_open(ro):
    ro.set("rw")
    ro.mark.touch()
    updater._record_attempts(ro.state, "v1", 1)
    assert ro.mode == "ro" and not ro.mark.exists()


class TestTheLogOfSelfUpgrade:
    """systemd opens it for the installer's run: on the read-only root it could not, and an open
    log there would keep the installer's window from closing."""

    STAMP = "20261222T120000"

    @pytest.mark.parametrize("mode,var_log,where", [("ro", 1, "/run"), ("ro", 2, "/var/log"), ("rw", 1, "/var/log")],
                             ids=["on-the-ro-root", "its-own-tmpfs", "rw-root"])
    def test_where_it_goes(self, ro, monkeypatch, mode, var_log, where):
        ro.set(mode)
        monkeypatch.setattr(ro_window, "_device", {"/": 1, "/var/log": var_log}.__getitem__)
        plan = selfupgrade.linux_plan("main", self.STAMP, 0)
        assert plan.log_path == f"{where}/remoteos-mcp-upgrade-{self.STAMP}.log"
        assert f"--property=StandardOutput=file:{plan.log_path}" in plan.argv
