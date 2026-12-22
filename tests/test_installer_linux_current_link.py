"""install-linux.sh: an update switches a link INSIDE the build store (#184).

On a box whose root is an overlay, /opt/remoteos-mcp-venvs persists while the link
/opt/remoteos-mcp-venv returns to its old target at every boot. The installer switched only that
link and then deleted the old build: the next boot had a dangling link, and the unit and the
updater (both start through it) were dead. Now `<store>/current` is switched, and the link the
units use points at it and never changes.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from linux_installer_harness import (
    CB_VERSION,
    K_ENV,
    SOURCE_VERSION,
    LinuxBox,
    builds,
    linux_box,
    output,
)

NEXT = ("def5678", "0.7.0.dev33")
AFTER_NEXT = ("fed8765", "0.7.0.dev34")


def _update(box: LinuxBox, source: tuple[str, str] = NEXT) -> None:
    box.add_source("main", *source)
    result = box.run()
    assert result.returncode == 0, output(result)
    assert box.state()["service"]["version"] == source[1]


def _current(box: LinuxBox) -> Path:
    return box.venv_store / "current"


def _assert_both_units_start(box: LinuxBox, version: str) -> None:
    """The python named by each unit's ExecStart exists, runs and has `version`."""
    for unit in (box.unit_path, box.updater_service):
        line = next(x for x in unit.read_text().splitlines() if x.startswith("ExecStart="))
        python = Path(line.removeprefix("ExecStart=").split()[0])
        assert python.exists(), f"{unit.name} starts {python}, which leads nowhere (203/EXEC)"
        code = "import importlib.metadata as m; print(m.version('remoteos-mcp'))"
        done = subprocess.run([python, "-c", code], capture_output=True, text=True, timeout=60, check=True)
        assert done.stdout.strip() == version, unit


def _new_layout(box: LinuxBox) -> None:
    """As this installer leaves a box."""


def _direct_layout(box: LinuxBox) -> None:
    """As the installers before #184 left it."""
    box.link_straight_to_the_build()


def _repaired_layout(box: LinuxBox) -> None:
    """The hand repair of a box that did not come up: the boot's link names a deleted build, and
    that name is a link to `current`."""
    build = box.link_straight_to_the_build()
    _current(box).symlink_to(build.name)
    (box.venv_store / "deleted-build.AAAAAA").symlink_to("current")
    box.venv_link.unlink()
    box.venv_link.symlink_to(box.venv_store / "deleted-build.AAAAAA")


Layout = Callable[[LinuxBox], None]
LAYOUTS = pytest.mark.parametrize("layout", [_new_layout, _direct_layout, _repaired_layout],
                                  ids=["current", "straight-to-the-build", "hand-repaired"])


def _box_in(layout: Layout, tmp_path: Path) -> LinuxBox:
    box = linux_box(tmp_path)
    result = box.run()
    assert result.returncode == 0, output(result)
    layout(box)
    box.boot()
    return box


class TestABootThatForgetsTheLink:
    @LAYOUTS
    def test_the_new_build_starts_after_the_boot(self, tmp_path: Path, layout: Layout) -> None:
        box = _box_in(layout, tmp_path)
        at_boot = os.readlink(box.venv_link)
        _update(box)

        box.reboot_with_link(at_boot)

        _assert_both_units_start(box, NEXT[1])
        assert box.state()["service"]["version"] == NEXT[1]

    @LAYOUTS
    def test_every_later_update_starts_after_a_boot_too(self, tmp_path: Path, layout: Layout) -> None:
        """Two updates with no boot between them, a boot, and one more update from there."""
        box = _box_in(layout, tmp_path)
        at_boot = os.readlink(box.venv_link)
        _update(box)
        _update(box, AFTER_NEXT)

        box.reboot_with_link(at_boot)
        _assert_both_units_start(box, AFTER_NEXT[1])

        _update(box, ("aaa1111", "0.7.0.dev35"))
        box.reboot_with_link(at_boot)
        _assert_both_units_start(box, "0.7.0.dev35")
        assert len([p for p in box.venv_store.iterdir() if not p.is_symlink()]) == 1, "old builds pile up"

    def test_a_box_that_already_lost_its_build_comes_up_again(self, tmp_path: Path) -> None:
        """The box as the boot left it: the link names a build that an update deleted."""
        box = _box_in(_direct_layout, tmp_path)
        gone = box.venv_store / "deleted-build.AAAAAA"
        box.venv_link.unlink()
        box.venv_link.symlink_to(gone)

        _update(box)
        box.reboot_with_link(str(gone))

        _assert_both_units_start(box, NEXT[1])

    def test_a_signal_while_the_boot_s_name_is_replaced_does_not_leave_it_missing(self, tmp_path: Path) -> None:
        box = _box_in(_direct_layout, tmp_path)
        at_boot = os.readlink(box.venv_link)
        box.add_source("main", *NEXT)
        box.inject_after('mv -T "$path" "$aside"', "kill -TERM $$")

        box.run()
        box.reboot_with_link(at_boot)

        _assert_both_units_start(box, NEXT[1])


    @pytest.mark.parametrize(
        ("after", "code"),
        [
            ("swap_venv", "kill -KILL $$"),
            ("disarm", "kill -TERM $$"),
            ('mv -T "$path" "$aside"', "kill -KILL $$"),
            ('ln -sfn "$target" "$link.tmp"', '[[ "$link" != "${path:-}" ]] || kill -KILL $$'),
        ],
        ids=["killed-after-the-switch", "ended-after-the-proof", "killed-between-the-renames", "killed-at-the-temp"],
    )
    def test_a_first_run_that_ended_early_and_a_second_one(self, tmp_path: Path, after: str, code: str) -> None:
        """The second run finds the link switched already: the boot's name must outlive the first."""
        box = _box_in(_direct_layout, tmp_path)
        at_boot = os.readlink(box.venv_link)
        box.add_source("main", *NEXT)
        box.inject_after(after, code)
        assert box.run().returncode != 0
        box.uninject()

        self._second_run_then_boot(box, at_boot)

    def test_a_first_run_that_failed_its_proof_with_nothing_to_go_back_to(self, tmp_path: Path) -> None:
        """The new files stay (stopped) for a re-run, and the re-run builds nothing."""
        box = _box_in(_direct_layout, tmp_path)
        at_boot = str(box.venv_store / "deleted-build.AAAAAA")
        box.venv_link.unlink()
        box.venv_link.symlink_to(at_boot)
        box.add_source("main", *NEXT)
        box.configure(service={"initialize_code": 500})
        assert box.run().returncode != 0
        box.configure(service={})

        self._second_run_then_boot(box, at_boot)

    def _second_run_then_boot(self, box: LinuxBox, at_boot: str) -> None:
        result = box.run()
        assert result.returncode == 0, output(result)
        name = Path(at_boot).name
        assert {p.name for p in box.venv_store.iterdir()} == {box.venv_target().name, "current", name}

        box.reboot_with_link(at_boot)

        _assert_both_units_start(box, NEXT[1])


class TestTheLayout:
    def _assert_new_layout(self, box: LinuxBox) -> None:
        assert os.readlink(box.venv_link) == str(_current(box))
        build = os.readlink(_current(box))
        assert "/" not in build and (box.venv_store / build).is_dir(), build

    def test_a_fresh_box(self, tmp_path: Path) -> None:
        box = _box_in(_new_layout, tmp_path)
        self._assert_new_layout(box)
        assert len(builds(box)) == 1

    @LAYOUTS
    def test_an_update_migrates_and_later_ones_leave_the_link_alone(self, tmp_path: Path, layout: Layout) -> None:
        box = _box_in(layout, tmp_path)
        _update(box)
        self._assert_new_layout(box)
        link = box.venv_link.lstat()

        _update(box, AFTER_NEXT)

        self._assert_new_layout(box)
        after = box.venv_link.lstat()
        assert (after.st_ino, after.st_mtime_ns) == (link.st_ino, link.st_mtime_ns), "the link was rewritten"

    def test_a_camera_box_venv_directory(self, tmp_path: Path) -> None:
        box = linux_box(tmp_path)
        box.install_camera_box(K_ENV)
        _update(box)
        self._assert_new_layout(box)
        assert builds(box) == [box.venv_target()]

    @LAYOUTS
    def test_a_second_run_changes_nothing(self, tmp_path: Path, layout: Layout) -> None:
        box = _box_in(layout, tmp_path)
        before, restarts = box.snapshot(), box.state()["restarts"]

        result = box.run()

        assert result.returncode == 0, output(result)
        assert box.snapshot() == before
        assert box.state()["restarts"] == restarts

    def test_a_link_that_leads_nowhere_is_pruned(self, tmp_path: Path) -> None:
        box = _box_in(_new_layout, tmp_path)
        (box.venv_store / "stale").symlink_to("a-build-that-is-gone")
        _update(box)
        assert builds(box) == [box.venv_target()]


def _links_and_builds(box: LinuxBox) -> dict[str, str]:
    paths = [box.venv_link, *box.venv_link.parent.glob(f"{box.venv_link.name}.*"), *box.venv_store.iterdir()]
    return {p.name: os.readlink(p) if p.is_symlink() else "dir" for p in paths}


class TestRollback:
    @LAYOUTS
    def test_a_failed_proof_puts_the_layout_back(self, tmp_path: Path, layout: Layout) -> None:
        box = _box_in(layout, tmp_path)
        before = _links_and_builds(box)
        box.add_source("main", *NEXT)
        box.configure(service={"initialize_code": 500, "only_version": NEXT[1]})

        result = box.run()

        assert result.returncode != 0, output(result)
        assert "Rolled back:" in output(result), output(result)
        assert _links_and_builds(box) == before
        assert box.state()["service"]["version"] == SOURCE_VERSION
        _assert_both_units_start(box, SOURCE_VERSION)

    @LAYOUTS
    @pytest.mark.parametrize(
        ("after", "code"),
        [
            ("SWAPPED=1 MODIFIED=1 CHANGED=1", "kill -TERM $$"),
            ('ln -sfn "$target" "$link.tmp"', '[[ "$link" != "$VENV_CURRENT" ]] || kill -TERM $$'),
            ('set_link "${NEW_BUILD##*/}" "$VENV_CURRENT"', "kill -TERM $$"),
            ('ln -sfn "$target" "$link.tmp"', '[[ "$link" != "$BOOT_NAME" ]] || kill -TERM $$'),
            ('ln -sfn "$target" "$link.tmp"', '[[ "$link" != "$VENV_LINK" ]] || kill -TERM $$'),
            ('say "Switched ${VENV_LINK} to ${NEW_BUILD}"', "kill -TERM $$"),
        ],
        ids=["before-the-first-change", "current-s-temp", "current-switched", "boot-name-s-temp", "link-s-temp",
             "all-switched"],
    )
    def test_a_signal_at_any_step_puts_the_layout_back(
        self, tmp_path: Path, layout: Layout, after: str, code: str
    ) -> None:
        box = _box_in(layout, tmp_path)
        before = _links_and_builds(box)
        box.add_source("main", *NEXT)
        box.inject_after(after, code)
        # A step this layout does not have (the link is right already): the signal comes here.
        box.inject_after('say "Switched ${VENV_LINK} to ${NEW_BUILD}"', "kill -TERM $$")

        result = box.run()

        assert result.returncode != 0, output(result)
        assert "Interrupted" in output(result), output(result)
        assert _links_and_builds(box) == before
        assert box.state()["service"]["version"] == SOURCE_VERSION

    def test_a_camera_box_venv_directory_is_put_back(self, tmp_path: Path) -> None:
        box = linux_box(tmp_path)
        box.install_camera_box(K_ENV)
        box.configure(service={"initialize_code": 500, "only_version": SOURCE_VERSION})

        result = box.run()

        assert "Rolled back:" in output(result), output(result)
        assert not box.venv_store.exists(), "the store this run created is left behind"
        assert box.venv_link.is_dir() and not box.venv_link.is_symlink()
        assert box.state()["service"]["version"] == CB_VERSION
