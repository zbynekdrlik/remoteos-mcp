"""The shop PC skill's run-settings.sh (#141), with a fake remoteos-call on PATH: which script text reaches
the Shell tool, and that nothing a caller passes can become PowerShell code."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from remoteos.platform import command as shell_command

SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "slovnormal-shop-pc"
SCRIPT = SKILL / "run-settings.sh"
MACHINE = "win-test-pokladna"

SITES = [f"https://{'a' * 50}.{'b' * 28}-{n}.test:65535" for n in range(5)]  # the longest list

OK = "ok something\r\nRESULT: OK, 8 settings read back\r\n"
FAILED = "FAILED x: y\nRESULT: FAILED (1): x\n"

FAKE_CALL = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
(here / "call.json").write_text(json.dumps(sys.argv[1:]))
sys.stdout.write((here / "out").read_text())
sys.stdout.flush()
sys.exit(int((here / "rc").read_text()))
"""


@pytest.fixture
def run(tmp_path):
    call = tmp_path / "remoteos-call"
    call.write_text(FAKE_CALL.format(python=sys.executable))
    call.chmod(0o755)

    def runner(*args: str, rc: int = 0, out: str = OK, script: Path = SCRIPT, shell: str = ""):
        (tmp_path / "rc").write_text(str(rc))
        (tmp_path / "out").write_text(out)
        argv = ["bash", "-c", f'"$0" "$@" {shell}', str(script)] if shell else ["bash", str(script)]
        result = subprocess.run([*argv, *args], capture_output=True, text=True, timeout=30,
                                env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, stdin=subprocess.DEVNULL)
        sent = tmp_path / "call.json"
        return result, json.loads(sent.read_text()) if sent.exists() else None

    return runner


@pytest.mark.parametrize(("args", "script", "mode", "text"), [
    (("optimize",), "optimize.ps1", "optimize", ""), (("keyboard",), "keyboard.ps1", "keyboard", ""),
    (("background",), "background.ps1", "background", ""),
    (("background", "shop1"), "background.ps1", "background", "shop1"),
    (("cleanup",), "cleanup.ps1", "cleanup", ""), (("onedrive",), "onedrive.ps1", "onedrive", ""),
    (("optimize", "https://app.example.test:443"), "optimize.ps1", "optimize", "https://app.example.test:443"),
    (("optimize", *SITES), "optimize.ps1", "optimize", " ".join(SITES)),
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


def test_a_result_line_that_matches_the_exit_code_is_the_result(run):
    result, _ = run(MACHINE, "keyboard")
    assert result.returncode == 0 and "RESULT: OK, 8 settings read back" in result.stdout
    result, _ = run(MACHINE, "keyboard", rc=1, out=FAILED)
    assert result.returncode == 1 and "FAILED x: y" in result.stdout and "UNKNOWN" not in result.stderr


@pytest.mark.parametrize(("rc", "out"), [
    (0, ""), (0, "ok something\n"), (0, FAILED), (0, OK + "more\n"), (0, "RESULT: OK\n"), (1, OK), (1, ""),
    (1, "x RESULT: FAILED (1): x\n"), (2, FAILED), (125, ""), (126, ""), (141, OK), (255, FAILED),
])
def test_anything_else_is_unknown_with_its_own_code(run, rc, out):
    result, _ = run(MACHINE, "keyboard", rc=rc, out=out)
    assert result.returncode == 3 and "state UNKNOWN" in result.stderr and f"exit code {rc}" in result.stderr


@pytest.mark.parametrize("shell", ["> /dev/full", ">&-"])
@pytest.mark.parametrize(("rc", "out"), [(0, OK), (1, FAILED)])
def test_a_lost_output_is_unknown(run, shell, rc, out):
    result, sent = run(MACHINE, "keyboard", shell=shell, rc=rc, out=out)
    assert sent and result.returncode == 3 and "state UNKNOWN" in result.stderr


@pytest.mark.parametrize("name", ["run-settings.sh", "set-autologon.sh"])
def test_the_scripts_start_bash_directly(name):
    # The env of ubuntu-26.04 (uutils) reopens a closed stdout as /dev/null: every write then "works" (#141)
    assert (SKILL / name).read_text().splitlines()[0] == "#!/bin/bash"


@pytest.mark.parametrize("args", [
    ("optimize",), ("optimize", *SITES), ("keyboard",), ("background", "x" * 15), ("cleanup",),
    ("onedrive",)])
def test_the_whole_windows_command_fits_with_a_clear_margin(run, monkeypatch, args):
    # What Windows gets: the Shell tool's own argv, with the longest python.exe path that Windows supports
    folder = "C:\\Program Files\\"
    python = folder + "p" * (259 - len(folder) - len("\\python.exe")) + "\\python.exe"
    assert len(python) == 259
    monkeypatch.setattr(shell_command, "_console_python", lambda: python)
    assert all(len(site) == 100 for site in SITES)
    _, sent = run(MACHINE, *args)
    line = subprocess.list2cmdline(shell_command.powershell_argv(sent[2]))
    assert python in line and len(line) < 32767 - 3000


@pytest.mark.parametrize("missing", ["settings-lib.ps1", "keyboard.ps1"])
def test_a_missing_file_is_refused_before_a_call(run, tmp_path, missing):
    copy = tmp_path / "skill"
    shutil.copytree(SKILL, copy)
    (copy / missing).unlink()
    result, sent = run(MACHINE, "keyboard", script=copy / "run-settings.sh")
    assert result.returncode == 2 and sent is None and "REFUSED" in result.stderr and missing in result.stderr


def test_a_missing_remoteos_call_is_refused(tmp_path):
    result = subprocess.run(["bash", str(SCRIPT), MACHINE, "keyboard"], capture_output=True, text=True, timeout=30,
                            env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL)
    assert result.returncode == 2 and "remoteos-call" in result.stderr and "nothing was sent" in result.stderr


def _start(tmp_path: Path, tool: str, text: str) -> subprocess.Popen:
    path = tmp_path / tool
    path.write_text(text)
    path.chmod(0o755)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    return subprocess.Popen(
        ["bash", str(SCRIPT), MACHINE, "keyboard"], text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env={"PATH": f"{tmp_path}:/usr/bin:/bin", "TMPDIR": str(tmp_path / "tmp")})


def _signal_after(process: subprocess.Popen, started: Path, number: int) -> tuple[str, str, float]:
    try:
        deadline = time.monotonic() + 20
        while not (started.exists() and started.read_text()) and time.monotonic() < deadline:
            time.sleep(0.02)
        at = time.monotonic()
        process.send_signal(number)
        out, err = process.communicate(timeout=20)
    finally:
        process.kill()
    return out, err, time.monotonic() - at


SIGNALS = [signal.SIGTERM, signal.SIGHUP, signal.SIGINT]


@pytest.mark.parametrize("number", SIGNALS)
def test_a_signal_stops_the_call_at_once_and_keeps_its_output(tmp_path, number):
    started = tmp_path / "started"
    process = _start(tmp_path, "remoteos-call", f"""#!{sys.executable}
import os, sys, time
print("ok the first setting", flush=True)
open({str(started)!r}, "w").write(str(os.getpid()))
time.sleep(60)
""")
    out, err, seconds = _signal_after(process, started, number)
    assert process.returncode == 3 and "state UNKNOWN" in err and "signal" in err, err
    assert "ok the first setting" in out and seconds < 10
    with pytest.raises(ProcessLookupError):
        os.kill(int(started.read_text()), 0)
    assert list((tmp_path / "tmp").iterdir()) == []


@pytest.mark.parametrize("number", SIGNALS)
def test_a_signal_before_the_call_says_that_nothing_was_sent(tmp_path, number):
    started, called = tmp_path / "started", tmp_path / "called"
    (tmp_path / "remoteos-call").write_text(f"#!/bin/sh\ntouch {called}\n")
    (tmp_path / "remoteos-call").chmod(0o755)
    process = _start(tmp_path, "cat", f"#!/bin/sh\necho x > {started}\nsleep 1\nexec /usr/bin/cat \"$@\"\n")
    _, err, _ = _signal_after(process, started, number)
    assert process.returncode == 2 and "signal" in err and "nothing was sent" in err, err
    assert "UNKNOWN" not in err and not called.exists()


def test_the_work_directory_is_removed_after_a_result(tmp_path):
    process = _start(tmp_path, "remoteos-call", f"#!/bin/sh\nls {tmp_path / 'tmp'} > {tmp_path / 'seen'}\n"
                     "echo 'RESULT: OK, 1 settings read back'\n")
    process.communicate(timeout=20)
    assert process.returncode == 0
    assert (tmp_path / "seen").read_text().strip() and list((tmp_path / "tmp").iterdir()) == []


def test_no_script_uses_the_folders_of_the_older_scripts():
    # Any account could have made those, and the first desktop.ps1 took an existing one over
    for script in SKILL.glob("*.ps1"):
        assert not re.search(r"'remoteos-shop-(pc|background)'", script.read_text()), script.name


def test_only_the_shared_function_makes_folders_and_files():
    for script in [SKILL / f"{name}.ps1" for name in ("keyboard", "background", "optimize", "cleanup", "onedrive")]:
        assert not re.search(r"CreateDirectory|Set-Acl|SetAccessControl|IO\.FileStream|WriteAll", script.read_text())
    library = (SKILL / "settings-lib.ps1").read_text()
    assert "Set-Acl" not in library
    # A delete only for the files of this run, before any change
    assert library.count("[IO.File]::Delete") == 1
    assert "[IO.File]::Delete" in library.split("function Exit-Unchanged", 1)[1].split("\n}\n", 1)[0]


def test_the_skill_says_what_was_measured_about_spotlight():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    step = text.split("14. **Background**", 1)[1].split("## The password commands", 1)[0]
    for word in ("Spotlight", "two Windows 10 PCs", "`BackgroundType` was absent", "not measured", "Windows 11",
                 "cause is unknown", "may not be restorable", "`HKCU\\Control Panel\\Desktop` `WallPaper`",
                 "`SPI_GETDESKWALLPAPER`", "recognised by its folder", "links are not resolved", "a solid colour",
                 "could not be copied"):
        assert word in step, word
    assert "Windows' own copy is enough" not in step


@pytest.mark.parametrize("args", [
    (), (MACHINE,), (MACHINE, "all"), (MACHINE, ""), (MACHINE, "keyboard", "x"), (MACHINE, "optimize", "x"),
    (MACHINE, "background", "'; calc; '"), (MACHINE, "background", "a b"), (MACHINE, "background", ""),
    (MACHINE, "background", "x" * 16), (MACHINE, "background", "a", "b"), (MACHINE, "background", "\u2019"),
    (MACHINE, "cleanup", "x"), (MACHINE, "onedrive", "x"), (MACHINE, "optimize", ""), (MACHINE, "optimize", "https://a.test"),
    (MACHINE, "optimize", "http://a.test:80"), (MACHINE, "optimize", "https://a.test:443/"),
    (MACHINE, "optimize", "https://[*.]a.test:443"), (MACHINE, "optimize", "https://*:443"),
    (MACHINE, "optimize", "https://a..test:443"), (MACHINE, "optimize", "https://a.test:0"),
    (MACHINE, "optimize", "https://a.test:65536"), (MACHINE, "optimize", "https://a.test:99999"),
    (MACHINE, "optimize", "https://A.test:443"), (MACHINE, "optimize", "https://u@a.test:443"),
    (MACHINE, "optimize", "https://a.test:443 https://b.test:443"), (MACHINE, "optimize", "https://a.test:443'; calc"),
    (MACHINE, "optimize", "https://a.test:443\n"), (MACHINE, "optimize", "https://" + "a" * 89 + ":443"),
    (MACHINE, "optimize", *[f"https://a{n}.test:443" for n in range(6)]),
    (MACHINE, "optimize", "https://a.test:443", ""),
    ("--config", "background"), ("linux-box", "keyboard"), ("win-x;y", "keyboard"),
])
def test_anything_else_is_refused_before_a_call(run, args):
    result, sent = run(*args)
    assert result.returncode == 2 and sent is None and "REFUSED" in result.stderr


def test_the_background_is_never_part_of_another_choice():
    for name in ("optimize.ps1", "keyboard.ps1", "cleanup.ps1", "onedrive.ps1", "settings-lib.ps1"):
        source = (SKILL / name).read_text()
        assert "SetWallpaper" not in source and "DesktopSpotlight" not in source, name
    assert "$ShopMode -cne 'background'" in (SKILL / "background.ps1").read_text()
    assert "$ShopMode -cne 'keyboard'" in (SKILL / "keyboard.ps1").read_text()
    for name in ("optimize", "cleanup", "onedrive"):
        assert f"$ShopMode -cne '{name}'" in (SKILL / f"{name}.ps1").read_text()
    assert not (SKILL / "desktop.ps1").exists()


def test_the_browser_policies_are_the_supported_ones_and_no_browser_is_closed():
    source = (SKILL / "optimize.ps1").read_text()
    for browser, names in {
        r"Google\Chrome": {"TranslateEnabled": 0, "DefaultBrowserSettingEnabled": 0, "PromotionsEnabled": 0,
                           "FeedbackSurveysEnabled": 0, "DefaultNotificationsSetting": 2,
                           "PasswordManagerEnabled": 0},
        r"Microsoft\Edge": {"TranslateEnabled": 0, "DefaultBrowserSettingEnabled": 0, "HideFirstRunExperience": 1,
                            "ShowRecommendationsEnabled": 0, "DefaultNotificationsSetting": 2,
                            "PasswordManagerEnabled": 0},
        r"Microsoft\EdgeUpdate": {"CreateDesktopShortcutDefault": 0},
    }.items():
        for name, value in names.items():
            assert f"@('HKLM:\\SOFTWARE\\Policies\\{browser}', '{name}', {value})" in source
    assert "PrivacySandbox" not in source  # Chromium marks these four policies as deprecated
    for script in SKILL.glob("*.ps1"):
        for line in script.read_text().splitlines():
            assert not re.search(r"(Stop-Process|taskkill|\.Kill\(|CloseMainWindow).*(chrome|edge)", line, re.I)


def test_the_scheduled_tasks_are_read_and_changed_without_the_cmdlets():
    # One broken entry makes Get-ScheduledTask fail for the whole PC (#148)
    for script in SKILL.glob("*.ps1"):
        assert not re.search(r"(Get|Disable)-ScheduledTask", script.read_text()), script.name
    assert "New-Object -ComObject Schedule.Service" in (SKILL / "settings-lib.ps1").read_text()


@pytest.mark.parametrize("name", ["optimize", "cleanup", "onedrive"])
def test_the_windows_tests_fakes_share_no_variable_with_the_script(name):
    # Names ignore case: the library's $folders replaced a fake's $global:Folders (#148)
    tests = Path(__file__).resolve().parent.parent / "tests_windows" / f"test_shop_pc_{name}.py"
    fakes = {one.lower() for one in re.findall(r"\$global:(\w+)", tests.read_text(encoding="utf-8"))}
    script = (SKILL / "settings-lib.ps1").read_text() + (SKILL / f"{name}.ps1").read_text()
    own = {one.lower() for one in re.findall(r"^\s*\$(?:script:)?(\w+)\s*\+?=", script, re.M)}
    own |= {one.lower() for one in re.findall(r"(?:foreach|for) \(\$(\w+)", script)}
    assert "folders" in own and fakes and not fakes & own


@pytest.mark.parametrize("name", ["optimize", "keyboard", "background", "cleanup", "onedrive"])
def test_no_script_replaces_a_variable_of_the_library(name):
    # A new $folders would replace the library's list of open folder handles; $times may only be added to
    own = re.findall(r"^\$(\w+) = ", (SKILL / "settings-lib.ps1").read_text(), re.M)
    assert {"failed", "applyErrors", "seen", "made", "folders", "times"} <= set(own)
    script = (SKILL / f"{name}.ps1").read_text()
    changed = {one.lower() for one in re.findall(r"\$(?:script:)?(\w+)\s*=(?!=)", script)}
    looped = {one.lower() for one in re.findall(r"foreach \(\$(\w+) in", script)}
    preferences = {"erroractionpreference", "progresspreference"}
    assert not (changed | looped) & ({one.lower() for one in own} - preferences)


def _step(start: str, end: str) -> str:
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    assert text.count(start) == 1
    return text.split(start, 1)[1].split(end, 1)[0]


def test_the_skill_stops_for_a_stored_password_and_has_one_narrow_exception():
    step = _step("9. **The admin account's", "Ask for the CURRENT and the NEW password")
    for word in ("`LogonType`", "1 or 6", "cannot be read", "approves a plan to update that task", "2 and 3",
                 "still count in step 10", "Any other value is unknown",
                 "Exception for a task that cannot be opened", "path privately", "its account is unknown",
                 "stored password there could break", "for that PC and that entry", 'never "check complete"',
                 "Never for a folder or list that cannot be read", "steps 11 to 14 stay open"):
        assert word in step, word
    old = _step("10. **Old accounts.**", "11. **Automatic sign-in**")
    for word in ("also with an exception", '"not removed, check not complete"', "does not close step 10"):
        assert word in old, word


def test_the_skill_says_what_to_do_after_an_unknown_run_and_failed_tasks():
    step = _step("6. **Optimization", "**Browser pop-ups.**")
    for word in ("no run is left", "FIRST snapshot", "original values", "Only then run", "`times`",
                 "fails again", "cannot be opened", "never restore", "old value was not saved", "Do not raise"):
        assert word in step, word
    assert step.index("no run is left") < step.index("FIRST snapshot") < step.index("Only then run")


def test_onedrive_is_only_in_its_own_step_script_and_ok():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    checklist = text.split("## Checklist", 1)[1].split("## Steps", 1)[0]
    assert re.search(r"^- \[ \] 6e\. .*owner's OK.* OneDrive", checklist, re.M)
    assert "OneDrive" not in _step("**6c.", "**6d.") and "OneDrive" not in (SKILL / "cleanup.ps1").read_text()
    step = _step("**6e. OneDrive.**", "7. **Copilot.**")
    for word in ("own OK", "run-settings.sh <machine> onedrive", "UserEmail", "UserCID", "`cid`",
                 "does not prove that nobody is signed in", "leftover `UserFolder`", "inside OneDrive", "for all users",
                 "-2147219813", "exit code alone", "tray icon", "mouse", "keep OneDrive", "do not run",
                 "No exception", "signature", "unexpected command", "the number of entries", "never clears",
                 "only the setup file", "unknown user", "link or cloud folder", "another user's snapshot",
                 "stays installed"):
        assert word in step, word
    text_lines = text.splitlines()
    [start] = [n for n, line in enumerate(text_lines) if line.startswith("   **6e. OneDrive.**")]
    assert text_lines[start - 1] == ""  # or it becomes part of the list above it
    # A call that times out ends the whole process tree (run_child)
    assert "can end the uninstaller partway" in step and "never stopped" not in step
    recovery = step.split("can end the uninstaller partway", 1)[1]
    order = [recovery.index(text) for text in (
        "exit 3", "no run is left", "no `OneDriveSetup.exe` runs", "Do not stop", "Keep every file",
        "run `onedrive` again", "finds the first snapshot itself", "only parts of OneDrive are left", "stays open")]
    assert order == sorted(order)
    after = _step("13. **After the restart.**", "14. **Background**")
    assert "OneDrive not back" in after
    router = (SKILL.parent.parent.parent / "CLAUDE.md").read_text(encoding="utf-8")
    assert "`onedrive.ps1`" in router and ".claude/rules/shop-pc-onedrive.md" in router
    rules = (SKILL.parent.parent / "rules" / "shop-pc-onedrive.md").read_text(encoding="utf-8")
    assert "onedrive.ps1" in rules.split("---")[1] and "test_shop_pc_onedrive.py" in rules.split("---")[1]


def test_the_skill_says_how_each_open_onedrive_failure_can_end():
    step = _step("**6e. OneDrive.**", "7. **Copilot.**")
    parts = [step.index(text) for text in ("**(a) A folder difference", "**(b) Only partly removed",
                                           "**(c) The first snapshot cannot be used")]
    assert parts == sorted(parts)
    end = step.index("**None of these hides")
    difference, partly, unusable = step[parts[0]:parts[1]], step[parts[1]:parts[2]], step[parts[2]:end]
    for word in ("only for that PC", "only `FAILED` line", "`removed OneDrive`", "privately", "`.changed`", "never OK",
                 '"OneDrive removed, folder difference reviewed, owner\'s exception"'):
        assert word in difference, word
    for word in ("stays open", "repair plan", "approves", "checked"):
        assert word in partly, word
    for word in ("nothing can prove", "Keep every file", "new first snapshot", "separate", "more than one", "never OK"):
        assert word in unusable, word
    for word in ("bad signature", "unexpected command", "another user's snapshot", "stays open",
                 "can be read and has no `user` or another one", "(c) does not apply"):
        assert word in step[end:end + 700], word


def test_the_skill_says_what_the_newer_onedrive_leaves_and_how_it_is_removed_by_hand():
    step = _step("**6e. OneDrive.**", "7. **Copilot.**")
    source = (SKILL / "onedrive.ps1").read_text()
    for word in ("OneDrive.Sync.Service.exe", "OneDriveStandaloneUpdater.exe", "/removeonedrive"):
        assert word in step and word in source, word
    for word in ("`Reporting`", "`Standalone Update`", "its uninstall command is missing", "more than one form",
                 "every snapshot without a `.done` file", "not covered here", "the scheduled tasks could not be read",
                 "no official source"):
        assert word in step, word
    partly = step.split("**(b) Only partly removed", 1)[1].split("**(c)", 1)[0]
    order = [partly.index(word) for word in (
        "approves", "only these are left", "End the process", "Delete the tasks", "Delete the files",
        "run `onedrive` again. Without a first snapshot")]
    assert order == sorted(order)
    for word in ("no first snapshot", "ends with this user's SID", "`(account unknown)`"):
        assert word in partly, word
    assert "step 6e (b)" in source and "Unregister" not in source and "DeleteTask" not in source


def test_the_skill_asks_about_onedrive_before_optimize_turns_its_autostart_off():
    step = _step("6. **Optimization", "**Browser pop-ups.**")
    question = step.index("BEFORE this step")
    assert question < step.index("run-settings.sh <machine> optimize")
    for word in ("autostart", "scheduled tasks", "stay usable", "no choice", "step 6 stays open"):
        assert word in step[max(0, question - 400):question + 500], word


def test_the_skill_keeps_outlook_unpins_it_and_lists_leftover_rules():
    checklist = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("## Checklist", 1)[1].split("## Steps", 1)[0]
    assert "Outlook" in checklist and "Outlook" in _step("**6c.", "**6d.")
    assert "Outlook" in _step("**6d. Taskbar pins, by hand.**", "**6e. OneDrive.**")
    assert "Outlook" in _step("13. **After the restart.**", "14. **Background**")
    leftover = _step("**5a. Leftover remote access.**", "6. **Optimization")
    assert "firewall rules of a program that was removed earlier" in leftover


@pytest.mark.parametrize(("rc", "out", "code"), [(0, OK, 0), (1, FAILED, 1), (126, "", 3)])
def test_the_wrapper_says_how_long_the_call_took(run, rc, out, code):
    result, _ = run(MACHINE, "keyboard", rc=rc, out=out)
    assert result.returncode == code
    assert re.search(r"^info: the call started at \d\d:\d\d:\d\d \(this computer\) and took \d+ s$",
                     result.stderr, re.M)
    assert "info: the call" not in run(MACHINE, "wrong")[0].stderr


def test_the_skill_proves_which_tasks_use_an_account_before_the_password_form():
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    step = text.split("9. **The admin account's", 1)[1].split("10. **Old accounts.**", 1)[0]
    before, form = step.split("Ask for the CURRENT and the NEW password", 1)
    assert "secret request" in form
    for word in ("Schedule.Service", "not `Get-ScheduledTask`", "elevated", "can see", "`GetTasks(1)`", "0x80070002",
                 "Both empty", "SID", "cannot be converted", "Group tasks", "**not complete**", "do not ask"):
        assert word in before, word
    old = text.split("10. **Old accounts.**", 1)[1].split("11. **Automatic sign-in**", 1)[0]
    assert "the task check from step 9" in old and "Schedule.Service" not in old
    assert "do not remove" in old


def test_the_skill_says_what_to_do_with_a_task_that_still_runs():
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    step = text.split("6. **Optimization", 1)[1].split("**Browser pop-ups.**", 1)[0]
    for word in ("state 2", "state 4", "run `optimize` again", "Never force a task to stop"):
        assert word in step, word


def test_each_step_is_in_the_checklist_and_checked_after_the_restart():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    checklist = text.split("## Checklist", 1)[1].split("## Steps", 1)[0]
    after = text.split("13. **After the restart.**", 1)[1].split("## The password commands", 1)[0]
    for word in ("remote access", "eyboard", "ackground", "pop-ups", "screen", "notifications",
                 "Preinstalled apps", "Edge desktop shortcuts", "Taskbar pins"):
        assert word in checklist, word
    for word in ("Slovak", "background", "remote access", "Managed by your organization"):
        assert word in after + text.split("## Steps", 1)[1].split("13. **After", 1)[0], word
    assert "Slovak" in after and "background" in after
    for word in ("removed apps", "kept apps", "Edge desktop shortcut", "taskbar", "screen-off", "screensaver",
                 "notifications"):
        assert word in after, word
    for command in ("optimize", "keyboard", "background", "cleanup", "onedrive"):
        assert re.search(rf"run-settings\.sh <machine> {command}\b", text), command


REMOVED = """Microsoft.549981C3F5F10 Microsoft.BingWeather Microsoft.GetHelp Microsoft.Getstarted
Microsoft.Microsoft3DViewer Microsoft.MicrosoftSolitaireCollection Microsoft.MixedReality.Portal Microsoft.SkypeApp
Microsoft.Wallet Microsoft.Windows.DevHome Microsoft.WindowsFeedbackHub Microsoft.WindowsMaps Microsoft.Xbox.TCUI
Microsoft.XboxApp Microsoft.XboxGameOverlay Microsoft.XboxGamingOverlay Microsoft.XboxIdentityProvider
Microsoft.XboxSpeechToTextOverlay Microsoft.YourPhone Microsoft.ZuneMusic Microsoft.ZuneVideo""".split()
KEPT = """Microsoft.WindowsCalculator Microsoft.Windows.Photos Microsoft.WindowsStore
microsoft.windowscommunicationsapps Microsoft.Office.OneNote Microsoft.MicrosoftStickyNotes Microsoft.People
Microsoft.OutlookForWindows""".split()


def _list(source: str, name: str) -> list[str]:
    return re.findall(r"'([^']*)'", source.split(f"${name} = @(", 1)[1].split("\n)", 1)[0])


def test_only_the_listed_apps_are_removed_by_their_exact_names():
    source = (SKILL / "cleanup.ps1").read_text()
    # The time starts before the first package list, and an error text is never used as the flag
    assert source.index("$started = Get-Date") < source.index("$removeNames") and "$readProblem" not in source
    assert _list(source, "removeNames") == REMOVED and _list(source, "keepNames") == KEPT
    assert "*" not in "".join(REMOVED + KEPT) and not set(REMOVED) & set(KEPT)
    # Only for this user, one package at a time by its full name; nothing is taken away from new users
    assert source.count("Remove-AppxPackage") == 1 and "Remove-AppxPackage -Package $one.fullName" in source
    assert not re.search(r"AllUsers|Provisioned", source)


def test_the_skill_names_each_app_plainly_and_lists_what_the_pc_has():
    step = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("**6c.", 1)[1].split("**6d.", 1)[0]
    block = step.split("<!-- app list -->", 1)[1].split("```powershell\n", 1)[1].split("```", 1)[0]
    assert re.findall(r"'(Microsoft\.[^']+)' = '[^']+'", block) == REMOVED
    assert not re.search(r"Remove-|Set-|AllUsers", block)
    for word in ("Windows 11", "Media Player", "default player", "plain names"):
        assert word in step, word


def test_a_shortcut_that_must_stay_needs_a_recorded_exception():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    checklist = text.split("## Checklist", 1)[1].split("## Steps", 1)[0]
    step = " ".join(text.split("**6c.", 1)[1].split("**6d.", 1)[0].split())
    after = " ".join(text.split("13. **After the restart.**", 1)[1].split("14. **Background**", 1)[0].split())
    assert "exception" in checklist and "exception" in after
    for word in ("only `FAILED` lines", "still exits with 1", "the owner approves", "record", "at most two",
                 "`it is still there`", "`so it was not removed: ask the owner`",
                 "A shortcut line without both texts has no exception",
                 "approves a manual fix",
                 "6c stays open", '"cleanup not run"'):
        assert word in step, word
    source = (SKILL / "cleanup.ps1").read_text()
    assert "it is still there" in source and "so it was not removed: ask the owner" in source


def test_the_skill_names_the_only_two_arguments_of_a_plain_edge_shortcut():
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    assert "`--source-shortcut-location=desktop`" in text and "(a profile choice is fine)" not in text
    assert "--source-shortcut-location=desktop" in (SKILL / "cleanup.ps1").read_text()


def test_the_skill_says_which_site_entries_stop_which_runs():
    text = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    for word in ("stops **every** run, also one without sites", "A **blocked** entry stops only runs with sites",
                 "step 6 stays open"):
        assert word in text, word


def test_the_taskbar_pins_are_never_changed_and_never_reported_as_ok():
    for script in SKILL.glob("*.ps1"):
        source = script.read_text()
        found = re.search(r"taskbarunpin|InvokeVerb|DoIt\(|LayoutModification|StartLayout", source, re.I)
        assert not found, script.name
    source = (SKILL / "cleanup.ps1").read_text()
    assert "NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail or Outlook)" in source
    step = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("**6c.", 1)[1].split("7. **Copilot.**", 1)[0]
    for word in ("NOT VERIFIED", "right-click", "Unpin from taskbar", "only the taskbar", "Zoom", "every other pin",
                 "owner's OK for that PC", "cannot be undone", "local data", "has no effect", "stay installed"):
        assert word in step, word


def test_the_tips_are_off_and_alerts_and_toasts_are_left_alone():
    source = (SKILL / "optimize.ps1").read_text()
    for name in ("SoftLandingEnabled", "SystemPaneSuggestionsEnabled", "SilentInstalledAppsEnabled",
                 "ScoobeSystemSettingEnabled"):
        assert f"'{name}'" in source
    for number in (310093, 338388, 338389, 338393, 353694, 353696):
        assert str(number) in source
    assert not re.search(r"PushNotifications|ToastEnabled|NOC_GLOBAL|SecurityHealth|PrintNotif", source)


def test_the_skill_checks_the_allowed_sites_before_they_are_blocked():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    step = text.split("6. **Optimization", 1)[1].split("**6a.", 1)[0]
    assert step.index("NotificationsAllowedForUrls") < step.index("run-settings.sh <machine> optimize")
    for word in ("owner", "https://<host>:<port>", "any port", "Saved passwords", "custom `--user-data-dir`",
                 "NotificationsBlockedForUrls", "both hives", "never changes the user", "COMPLETE",
                 "counts as a different entry", "save it, remove it, then pass", "cloud", "chrome://policy"):
        assert word in step, word
    block = step.split("<!-- notification sites -->", 1)[1].split("```powershell\n", 1)[1].split("```", 1)[0]
    # A .NET JSON error holds the whole file: no error text, and no path, may be printed
    assert not re.search(r"\$_|\$Error\b|Exception|Write-Error", block) and block.count("catch {") == 4


def test_the_skill_says_when_the_old_background_is_uncertain():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    step = " ".join(text.split("14. **Background**", 1)[1].split("## The password commands", 1)[0].split())
    for word in ("`mode: uncertain`", "the two sources disagree", "reported by SPI or the API stops",
                 "only in HKCU gives a `WARNING`", "also when a picture was not copied"):
        assert word in step, word
