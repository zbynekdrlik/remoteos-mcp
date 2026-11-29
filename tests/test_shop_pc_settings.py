"""The shop PC skill's run-settings.sh (#141), with a fake remoteos-call on PATH: which script text reaches
the Shell tool, and that nothing a caller passes can become PowerShell code."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "slovnormal-shop-pc"
SCRIPT = SKILL / "run-settings.sh"
MACHINE = "win-test-pokladna"

FAKE_CALL = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
(here / "call.json").write_text(json.dumps(sys.argv[1:]))
sys.exit(int((here / "rc").read_text()))
"""


@pytest.fixture
def run(tmp_path):
    call = tmp_path / "remoteos-call"
    call.write_text(FAKE_CALL.format(python=sys.executable))
    call.chmod(0o755)

    def runner(*args: str, rc: int = 0) -> tuple[subprocess.CompletedProcess, list[str] | None]:
        (tmp_path / "rc").write_text(str(rc))
        result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
                                env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, stdin=subprocess.DEVNULL)
        sent = tmp_path / "call.json"
        return result, json.loads(sent.read_text()) if sent.exists() else None

    return runner


@pytest.mark.parametrize(("args", "script", "mode", "text"), [
    (("optimize",), "optimize.ps1", "optimize", ""), (("keyboard",), "desktop.ps1", "keyboard", ""),
    (("background",), "desktop.ps1", "background", ""), (("background", "shop1"), "desktop.ps1", "background", "shop1"),
])
def test_the_shell_gets_the_choice_the_library_and_the_script(run, args, script, mode, text):
    result, sent = run(MACHINE, *args)
    assert result.returncode == 0, result.stderr
    machine, tool, command, *options = sent
    assert (machine, tool) == (MACHINE, "Shell") and options == ["--timeout", "180"]
    first, rest = command.split("\n", 1)
    assert first == f"$ShopMode = '{mode}'; $ShopText = '{text}'"
    library = (SKILL / "settings-lib.ps1").read_text()
    assert rest == (library + (SKILL / script).read_text()).rstrip("\n")
    # One Windows command line: 32 767 characters, with every quote escaped
    assert command.isascii() and len(command) + command.count('"') < 30000


@pytest.mark.parametrize("rc", [1, 125, 126])
def test_the_exit_code_is_the_remote_one(run, rc):
    assert run(MACHINE, "keyboard", rc=rc)[0].returncode == rc


@pytest.mark.parametrize("args", [
    (), (MACHINE,), (MACHINE, "all"), (MACHINE, ""), (MACHINE, "keyboard", "x"), (MACHINE, "optimize", "x"),
    (MACHINE, "background", "'; calc; '"), (MACHINE, "background", "a b"), (MACHINE, "background", ""),
    (MACHINE, "background", "x" * 16), (MACHINE, "background", "a", "b"), (MACHINE, "background", "\u2019"),
    ("--config", "background"), ("linux-box", "keyboard"), ("win-x;y", "keyboard"),
])
def test_anything_else_is_refused_before_a_call(run, args):
    result, sent = run(*args)
    assert result.returncode == 2 and sent is None and "REFUSED" in result.stderr


def test_the_background_is_never_part_of_another_choice():
    source = (SKILL / "optimize.ps1").read_text()
    assert "Wallpaper" not in source and "DesktopSpotlight" not in source
    assert re.search(r"if \(\$ShopMode -ceq 'background'\)", (SKILL / "desktop.ps1").read_text())


def test_the_browser_policies_are_the_supported_ones_and_no_browser_is_closed():
    source = (SKILL / "optimize.ps1").read_text()
    for browser, names in {
        r"Google\Chrome": {"TranslateEnabled": 0, "DefaultBrowserSettingEnabled": 0, "PromotionsEnabled": 0,
                           "FeedbackSurveysEnabled": 0},
        r"Microsoft\Edge": {"TranslateEnabled": 0, "DefaultBrowserSettingEnabled": 0, "HideFirstRunExperience": 1,
                            "ShowRecommendationsEnabled": 0},
    }.items():
        for name, value in names.items():
            assert f"@('HKLM:\\SOFTWARE\\Policies\\{browser}', '{name}', {value})" in source
    assert "PrivacySandbox" not in source  # Chromium marks these four policies as deprecated
    for script in SKILL.glob("*.ps1"):
        for line in script.read_text().splitlines():
            assert not re.search(r"(Stop-Process|taskkill|\.Kill\(|CloseMainWindow).*(chrome|edge)", line, re.I)


def test_each_step_is_in_the_checklist_and_checked_after_the_restart():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    checklist = text.split("## Checklist", 1)[1].split("## Steps", 1)[0]
    after = text.split("13. **After the restart.**", 1)[1].split("## The password commands", 1)[0]
    for word in ("remote access", "eyboard", "ackground", "pop-ups"):
        assert word in checklist, word
    for word in ("Slovak", "background", "remote access", "Managed by your organization"):
        assert word in after + text.split("## Steps", 1)[1].split("13. **After", 1)[0], word
    assert "Slovak" in after and "background" in after
    for command in ("optimize", "keyboard", "background"):
        assert re.search(rf"run-settings\.sh <machine> {command}\b", text), command
