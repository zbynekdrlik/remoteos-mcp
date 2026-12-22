"""The real Accessibility API against a live window (#37): the real ``HIServices``, no fakes.

What the fake in tests/test_mac_ax.py assumes is proven here: the refs, the bounds, a press, a set
value, typed keys, and the refusals. ``window_app.py`` is the window.
"""

from __future__ import annotations

import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

from remoteos.element_tree import StaleRef
from remoteos.platform.mac import availability, ax, desktop

SLOVAK = "Žltý kôň ďakuje – €"
APP = Path(__file__).with_name("window_app.py")
SHOWN_S = 30
EFFECT_S = 10


@dataclass
class Window:
    title: str
    marker: Path
    process: subprocess.Popen

    def element(self, name: str):
        found = [item for item in desktop.element_tree(self.title).items if item.name == name]
        assert len(found) == 1, f"{name}: {found}"
        return found[0]

    def saved(self) -> str:
        """The text Save wrote; the wait ends as soon as the file is there."""
        assert wait_for(lambda: self.marker.exists() and self.marker.read_text(encoding="utf-8"), EFFECT_S)
        return self.marker.read_text(encoding="utf-8")


def reads(title: str) -> bool:
    """The app answers for its window. Not yet while it starts."""
    try:
        tree = desktop.element_tree(title)
    except (LookupError, ax._NotAnswered):
        return False
    return bool(tree.items)


def front_title() -> str:
    try:
        return desktop.element_tree().title
    except (LookupError, ax._NotAnswered):
        return ""


def wait_for(condition, limit: float) -> bool:
    deadline = time.monotonic() + limit
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


@pytest.fixture
def window(tmp_path):
    title = f"remoteos {uuid.uuid4().hex[:8]}"
    marker = tmp_path / "saved.txt"
    process = subprocess.Popen([sys.executable, str(APP), title, str(marker)])
    try:
        shown = wait_for(lambda: any(w.pid == process.pid for w in desktop.enumerate_windows()), SHOWN_S)
        assert shown, f"no window in {SHOWN_S} s, the app's exit code: {process.poll()}"
        assert wait_for(lambda: reads(title), SHOWN_S), f"the window gave no elements in {SHOWN_S} s"
        yield Window(title, marker, process)
    finally:
        process.kill()
        process.wait(10)


def test_the_session_and_the_accessibility_permission_are_there():
    """The precondition of every other test: a runner without it is a red job, never a skip."""
    assert availability.diagnose("accessibility") is None
    assert availability.diagnose("input") is None


def test_the_tree_lists_the_controls_with_their_roles_and_bounds(window):
    tree = desktop.element_tree(window.title)
    items = {item.name: item for item in tree.items}
    assert tree.title == window.title
    assert not tree.truncated
    assert (items["Field"].role, items["Save"].role, items["Off"].role) == ("Edit", "Button", "Button")
    assert items["Save"].enabled and not items["Off"].enabled

    left, top, right, bottom = next(w.rect for w in desktop.enumerate_windows() if w.pid == window.process.pid)
    for name in ("Field", "Save", "Off", "Notes"):
        x1, y1, x2, y2 = items[name].rect
        assert left <= x1 < x2 <= right and top <= y1 < y2 <= bottom, (name, items[name].rect)
    assert items["Field"].rect[1] < items["Save"].rect[1]  # y grows downwards, as on the screen


def test_type_element_sets_the_field_and_click_element_presses_the_button(window):
    assert "Set the value" in desktop.type_element(window.element("Field").ref, SLOVAK)
    assert "Invoked" in desktop.click_element(window.element("Save").ref)
    assert window.saved() == SLOVAK


def test_the_mouse_and_the_keys_reach_what_the_tree_shows(window):
    """The bounds are the mouse's own space, and typed keys arrive with their diacritics."""
    field, save = window.element("Field").rect, window.element("Save").rect
    desktop.type_text(SLOVAK, (field[0] + field[2]) // 2, (field[1] + field[3]) // 2)
    desktop.click((save[0] + save[2]) // 2, (save[1] + save[3]) // 2)
    assert window.saved() == SLOVAK


def test_a_disabled_button_is_refused(window):
    with pytest.raises(RuntimeError, match="disabled"):
        desktop.click_element(window.element("Off").ref)
    assert not window.marker.exists()


def test_a_read_only_text_is_refused(window):
    with pytest.raises(RuntimeError, match="read-only"):
        desktop.type_element(window.element("Notes").ref, "x")


def test_a_ref_of_a_closed_window_is_stale(window):
    ref = window.element("Save").ref
    window.process.kill()
    window.process.wait(10)
    with pytest.raises(StaleRef):
        desktop.click_element(ref)


def test_the_front_window_is_the_app_that_was_activated(window):
    assert wait_for(lambda: front_title() == window.title, EFFECT_S)
    marked, _cut = desktop.marked_elements()
    assert {"Field", "Save"} <= {entry["text"] for entry in marked}
