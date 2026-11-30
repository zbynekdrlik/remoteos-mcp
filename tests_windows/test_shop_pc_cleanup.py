"""The shop PC skill's cleanup.ps1 (#141) in Windows PowerShell 5.1: the listed apps and the Edge desktop shortcuts.

Get-AppxPackage and Remove-AppxPackage are fakes, so no app is removed from the runner. What that leaves unproven:
the real removal, its error texts and its time. One test reads the real packages, to check the properties that the
script relies on. The shortcuts are real .lnk files on two desktops of the test's own.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import winreg
from pathlib import Path

import pytest
from shop_pc_harness import SKILL, powershell, q, read_values, redirect, settings_script, write_values

from remoteos.platform.command import powershell_argv

SCRIPT = settings_script("cleanup.ps1", "cleanup")
SNAPSHOTS = "remoteos-shop-pc-snapshots"
NAME = "Microsoft Edge.lnk"
TASKBAND = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Taskband"
KEPT = ("Microsoft.WindowsCalculator", "Microsoft.Windows.Photos", "Microsoft.WindowsStore",
        "microsoft.windowscommunicationsapps", "Microsoft.Office.OneNote", "Microsoft.MicrosoftStickyNotes",
        "Microsoft.People", "Microsoft.OutlookForWindows")

FAKES = r"""
function App($Name, $Version = '1.0.0.0', $Framework = $false, $Fixed = $false) {
    [pscustomobject]@{ Name = $Name; PackageFullName = "${Name}_${Version}_x64__test"; IsFramework = $Framework
        NonRemovable = $Fixed } }
$global:Apps = New-Object 'Collections.Generic.List[object]'
foreach ($n in 'Microsoft.BingWeather', 'Microsoft.ZuneMusic', 'Microsoft.BingWeatherPlus', 'Microsoft.Windows.Cortana',
    KEPT) { $global:Apps.Add((App $n)) }
$global:Reads = 0
function Get-AppxPackage { $global:Reads++; $global:Apps.ToArray() }
function Gone($Package) { foreach ($a in $global:Apps.ToArray()) {
    if ($a.PackageFullName -ceq $Package) { [void]$global:Apps.Remove($a) } } }
function Remove-AppxPackage { param($Package) [Console]::Out.WriteLine("REMOVE $Package"); Gone $Package }
function Stop-Process { throw 'cleanup stops no process' }
"""


class Pc:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data, self.desktop, self.public, self.appdata = (
            tmp_path / name for name in ("ProgramData", "Desktop", "Public Desktop", "AppData"))
        self.pins = self.appdata / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
        for folder in (self.data, self.desktop, self.public, self.pins):
            folder.mkdir(parents=True)
        self.set(TASKBAND, {"Favorites": (b"\x00\x01pins\xff", winreg.REG_BINARY)})

    def set(self, path: str, values: dict) -> None:
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}"))
        write_values(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}", values)

    def run(self, breaks: str = "", data: str | None = None, as_text: bool = False, mode: str = "cleanup",
            text: str = "", link: str = "") -> tuple[int, str]:
        script = redirect(settings_script("cleanup.ps1", mode, text), self.root)
        if link:  # instead of the real shortcut object
            real = "(New-Object -ComObject WScript.Shell).CreateShortcut($Path)"
            assert script.count(real) == 1
            script = script.replace(real, link)
        for name, path in {"DesktopDirectory": self.desktop, "CommonDesktopDirectory": self.public,
                           "ApplicationData": self.appdata}.items():
            assert script.count(f"[Environment]::GetFolderPath('{name}')") == 1
            script = script.replace(f"[Environment]::GetFolderPath('{name}')", q(path))
        fakes = FAKES.replace("KEPT", ", ".join(q(name) for name in KEPT)) + breaks + "\n"
        path = self.tmp / "run.ps1"
        path.write_text(fakes + script, encoding="utf-8-sig")
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
        if as_text:  # only the real text counts for the command line's limit
            (self.tmp / "fakes.ps1").write_text(fakes, encoding="utf-8")
            argv = powershell_argv(
                f". ([ScriptBlock]::Create([IO.File]::ReadAllText({q(self.tmp / 'fakes.ps1')})))\n" + script)
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="oem", timeout=180, stdin=subprocess.DEVNULL,
            env={**os.environ, "ProgramData": data or str(self.data)})
        return result.returncode, result.stdout + result.stderr

    def files(self) -> list[Path]:
        # Only Windows' own shell caches are left out: they appeared in this fake ProgramData when a case got as far as
        # reading a shortcut (CI logs: cversions.2.db, {GUID}.2.ver*.db), so this is not a file of the script
        caches = self.data / "Microsoft" / "Windows" / "Caches"
        return [path for path in self.data.rglob("*") if path.is_file() and path.parent != caches]

    def snapshot(self) -> dict:
        [path] = self.data.rglob("*.json")
        return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def pc(tmp_path):
    case = Pc(tmp_path)
    try:
        yield case
    finally:
        powershell(f"$ErrorActionPreference='Stop'; Remove-Item {q(case.root)} -Recurse")


def edge() -> str:
    return powershell("Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) "
                      "'Microsoft\\Edge\\Application\\msedge.exe'")


def shortcut(path: Path, target: str, arguments: str = "") -> bytes:
    powershell(f"$ErrorActionPreference='Stop'; $l = (New-Object -ComObject WScript.Shell).CreateShortcut({q(path)})\n"
               f"$l.TargetPath = {q(target)}; $l.Arguments = {q(arguments)}; $l.Save()")
    return path.read_bytes()


def _removed(out: str) -> list[str]:
    return re.findall(r"^REMOVE (\S+)", out, re.M)


def _failed(out: str, *says: str) -> None:
    lines = [line for line in out.splitlines() if line.startswith("FAILED")]
    assert any(all(text in line for text in says) for line in lines), out
    assert out.strip().splitlines()[-1].startswith(f"RESULT: FAILED ({len(lines)})") and "RESULT: OK" not in out


# --- the apps -------------------------------------------------------------------------------------


def test_only_the_listed_apps_are_removed(pc):
    code, out = pc.run()
    assert code == 0, out
    # Names that only start the same, or are not on the list, stay
    assert _removed(out) == ["Microsoft.BingWeather_1.0.0.0_x64__test", "Microsoft.ZuneMusic_1.0.0.0_x64__test"]
    assert "removed app Microsoft.BingWeather: Microsoft.BingWeather_1.0.0.0_x64__test" in out
    assert "ok app Microsoft.SkypeApp: it was not installed" in out
    for name in KEPT:
        assert f"ok kept app {name}: still installed" in out
    assert re.search(r"RESULT: OK, 31 settings read back\s*\Z", out), out  # 21 apps, 8 kept apps, 2 desktops


def test_the_snapshot_holds_what_was_installed_before(pc):
    assert pc.run()[0] == 0
    snapshot = pc.snapshot()
    apps = {app["name"]: app for app in snapshot["apps"]}
    assert set(apps) == {"Microsoft.BingWeather", "Microsoft.ZuneMusic", *KEPT}
    assert apps["Microsoft.ZuneMusic"] == {
        "name": "Microsoft.ZuneMusic", "fullName": "Microsoft.ZuneMusic_1.0.0.0_x64__test", "framework": False,
        "nonRemovable": False}


def test_every_package_of_a_listed_name_is_removed(pc):
    code, out = pc.run("$global:Apps.Add((App 'Microsoft.ZuneMusic' '2.0.0.0'))\n")
    assert code == 0 and len(_removed(out)) == 3, out


@pytest.mark.parametrize("extra", ["$true $false", "$false $true", "$null $false", "$false $null"])
def test_a_framework_or_non_removable_or_unclear_package_is_never_removed(pc, extra):
    code, out = pc.run(f"$global:Apps.Add((App 'Microsoft.XboxApp' '1.0.0.0' {extra}))\n")
    assert code == 1 and "REMOVE Microsoft.XboxApp" not in out, out
    _failed(out, "app Microsoft.XboxApp", "never removed", "still installed")
    assert len(_removed(out)) == 2  # the others are


@pytest.mark.parametrize(("remove", "says"), [
    ("throw 'denied'", ("denied", "still installed: Microsoft.ZuneMusic_1")),
    ("", ("still installed: Microsoft.ZuneMusic_1",)),
    ("Gone $Package; throw 'odd'", ("odd", "it is no longer installed")),
    ("Gone $Package; $global:Apps.Add((App 'Microsoft.ZuneMusic' '9.0.0.0'))",
     ("still installed: Microsoft.ZuneMusic_9", "gone: Microsoft.ZuneMusic_1")),
])
def test_an_app_that_was_not_removed_cleanly_is_a_failure_and_the_others_go_on(pc, remove, says):
    code, out = pc.run("function Remove-AppxPackage { param($Package)\n"
                       f"if ($Package -like '*ZuneMusic*') {{ {remove} }} else {{ Gone $Package }} }}\n")
    assert code == 1 and "removed app Microsoft.ZuneMusic" not in out, out
    assert "removed app Microsoft.BingWeather: " in out
    _failed(out, "app Microsoft.ZuneMusic", *says)


def test_a_partly_removed_name_says_what_is_gone_and_what_is_left(pc):
    code, out = pc.run("$global:Apps.Add((App 'Microsoft.ZuneMusic' '2.0.0.0'))\n"
                       "function Remove-AppxPackage { param($Package)\n"
                       "if ($Package -like '*_2.0*') { throw 'denied' }; Gone $Package }\n")
    assert code == 1, out
    _failed(out, "denied", "still installed: Microsoft.ZuneMusic_2", "gone: Microsoft.ZuneMusic_1")


def test_a_kept_app_that_is_gone_is_a_failure(pc):
    code, out = pc.run("function Remove-AppxPackage { param($Package) Gone $Package; "
                       "Gone 'Microsoft.WindowsStore_1.0.0.0_x64__test' }\n")
    assert code == 1, out
    _failed(out, "kept app Microsoft.WindowsStore", "it is gone")


def test_a_kept_app_that_was_never_there_is_not_called_installed(pc):
    code, out = pc.run("Gone 'Microsoft.People_1.0.0.0_x64__test'\n")
    assert code == 0 and "ok kept app Microsoft.People: it was not installed" in out, out


@pytest.mark.parametrize("second", ["throw 'cannot read'", "@()", "throw (New-Object Exception '')"])
def test_apps_that_cannot_be_read_back_are_not_called_removed(pc, second):
    code, out = pc.run("function Remove-AppxPackage { }\nfunction Get-AppxPackage { $global:Reads++\n"
                       f"if ($global:Reads -gt 1) {{ {second} }} else {{ $global:Apps.ToArray() }} }}\n")
    assert code == 1 and "removed app" not in out and "still installed" not in out, out
    assert "it is gone" not in out
    for name in ("Microsoft.BingWeather", "Microsoft.SkypeApp"):
        _failed(out, f"app {name}", "could not be read back: ", "Exception:")
    _failed(out, "kept app Microsoft.People", "could not be read back")


def test_a_slow_run_starts_no_more_removals_and_says_so(pc):
    # A call that runs out of time is stopped and its whole answer is lost
    script_limit = re.search(r"TotalSeconds -gt (\d+)\)", SCRIPT)
    assert script_limit and int(script_limit[1]) <= 100  # run-settings.sh waits 180 s
    code, out = pc.run("$global:Clock = 0\nfunction Get-Date { param($Format) if ($Format) { return 'now' }\n"
                       f"$global:Clock += {script_limit[1]}1; ([datetime]'2026-01-01').AddSeconds($global:Clock) }}\n")
    assert code == 1 and _removed(out) == [], out
    _failed(out, "app Microsoft.ZuneMusic", "not tried", "still installed")


def test_a_slow_first_read_uses_up_the_time_too(pc):
    code, out = pc.run("$global:Clock = 0\nfunction Get-Date { param($Format) if ($Format) { return 'now' }\n"
                       "([datetime]'2026-01-01').AddSeconds($global:Clock) }\n"
                       "function Get-AppxPackage { $global:Clock += 101; $global:Apps.ToArray() }\n")
    assert code == 1 and _removed(out) == [], out
    _failed(out, "app Microsoft.ZuneMusic", "not tried", "still installed")


# --- the Edge desktop shortcuts -------------------------------------------------------------------


SOURCE = "--source-shortcut-location=desktop"
PROFILE, QUOTED = "--profile-directory=Default", '--profile-directory="Profile 1"'
URL = "https://app.example.test"


@pytest.mark.parametrize("arguments", [
    "", PROFILE, QUOTED, SOURCE, f"{SOURCE} {PROFILE}", f"{PROFILE} {SOURCE}", f"{SOURCE} {QUOTED}",
    f"{QUOTED} {SOURCE}"])
def test_edge_shortcuts_on_both_desktops_are_saved_and_removed(pc, arguments):
    old = {place: shortcut(folder / NAME, edge(), arguments)
           for place, folder in (("user", pc.desktop), ("public", pc.public))}
    others = [pc.desktop / "Shop.lnk", pc.public / "Microsoft Edge (2).lnk"]
    for path in others:
        shortcut(path, edge())
    code, out = pc.run()
    assert code == 0 and out.count("removed Edge desktop shortcut") == 2, out
    assert [*pc.desktop.iterdir(), *pc.public.iterdir()] == others
    saved = {entry["place"]: entry for entry in pc.snapshot()["shortcuts"]}
    assert set(saved) == {"user", "public"}
    for place, folder in (("user", pc.desktop), ("public", pc.public)):
        assert saved[place]["source"] == str(folder / NAME) and saved[place]["problem"] == ""
        copy = Path(saved[place]["copy"])
        assert copy.parent == pc.data / SNAPSHOTS and copy.read_bytes() == old[place]
        sddl = powershell(f"(Get-Acl -LiteralPath {q(copy)}).Sddl")
        assert sddl.startswith(("O:BA", "O:SY")) and "D:P" in sddl, sddl
        assert all(ace.rstrip(")").endswith((";;;BA", ";;;SY")) for ace in sddl.split("(")[1:]), sddl
    assert str(pc.desktop) not in out


@pytest.mark.parametrize(("target", "arguments", "says"), [
    (r"C:\Windows\notepad.exe", "", "another program"), (r"C:\Tools\msedge.exe", "", "another program"),
    ("", "--app=https://app.example.test", "arguments"), ("", "https://app.example.test", "arguments"),
    ("", "--profile-directory=Default --app=https://app.example.test", "arguments"),
    ("", "--profile-directory=Default https://app.example.test", "arguments"),
    *(("", arguments, "arguments") for arguments in (
        "--source-shortcut-location=taskbar", SOURCE + "2", "--source-shortcut-location=", "--source-shortcut-location",
        '--source-shortcut-location="desktop"', f'"{SOURCE}"', SOURCE.upper(),
        f"{SOURCE} {SOURCE}", f"{SOURCE} {PROFILE} {SOURCE}", f"{PROFILE} {SOURCE} {PROFILE}", f"{PROFILE} {PROFILE}",
        f"{SOURCE} --kiosk", f"--kiosk {SOURCE}", f"{PROFILE} --kiosk {SOURCE}", f"{SOURCE} {PROFILE} --kiosk",
        f"{SOURCE} {URL}", f"{URL} {SOURCE}", f"{SOURCE} {URL} {PROFILE}", f"{PROFILE} {SOURCE} {URL}",
        f"{SOURCE} --app={URL}", f'{SOURCE} "{URL}"',
        # Quotes: no space after one, one left open, and a backslash before one (part of the value for Windows)
        f"{QUOTED}{SOURCE}", f'{SOURCE} --profile-directory="Default', f'--profile-directory="a"{URL} {SOURCE}',
        # A value that the shell expands later
        "--profile-directory=%X%", '--profile-directory="%X%"', f'{SOURCE} --profile-directory="a %X%"',
        f"--profile-directory=a%X% {SOURCE}",
        r'--profile-directory="a\"', rf'--profile-directory="a\" {SOURCE}',
        rf'{SOURCE} --profile-directory="a\" "{URL}"',
    )),
])
def test_a_shortcut_that_is_not_plain_edge_stays_and_is_a_failure(pc, target, arguments, says):
    before = shortcut(pc.desktop / NAME, target or edge(), arguments)
    code, out = pc.run()
    assert code == 1 and (pc.desktop / NAME).read_bytes() == before, out
    _failed(out, "Edge desktop shortcut (user)", says, "it is still there")
    assert "app.example.test" not in out and str(pc.desktop) not in out


@pytest.mark.parametrize(("arguments", "removed"), [("''", True), ("$null", False)])
def test_arguments_that_could_not_be_read_are_not_no_arguments(pc, arguments, removed):
    # PowerShell turns an error in a COM property into $null
    shortcut(pc.desktop / NAME, edge())
    code, out = pc.run(link=f"([pscustomobject]@{{ TargetPath = {q(edge())}; Arguments = {arguments} }})")
    assert (code == 0) is removed and (pc.desktop / NAME).exists() is not removed, out
    if not removed:
        _failed(out, "Edge desktop shortcut (user)", "arguments", "it is still there")


def test_a_file_that_is_no_shortcut_stays(pc):
    (pc.public / NAME).write_bytes(b"not a shortcut")
    code, out = pc.run()
    assert code == 1 and (pc.public / NAME).read_bytes() == b"not a shortcut", out
    _failed(out, "Edge desktop shortcut (public)", "it is still there")


def test_a_shortcut_that_changed_after_its_copy_stays(pc):
    shortcut(pc.desktop / NAME, edge())
    other = shortcut(pc.tmp / "other.lnk", r"C:\Windows\notepad.exe")
    code, out = pc.run("function Remove-AppxPackage { param($Package) Gone $Package\n"
                       f"[IO.File]::Copy({q(pc.tmp / 'other.lnk')}, {q(pc.desktop / NAME)}, $true) }}\n")
    assert code == 1 and (pc.desktop / NAME).read_bytes() == other, out
    _failed(out, "Edge desktop shortcut (user)", "changed", "it is still there")


@pytest.mark.parametrize("answer", ['throw new Exception("denied");', "return true;", "return false;"])
def test_a_shortcut_that_could_not_be_removed_is_a_failure(pc, answer):
    shortcut(pc.desktop / NAME, edge())
    code, out = pc.run("Add-Type -TypeDefinition 'using System; public static class ShopPcFile { "
                       f"public static bool DeleteIfSame(string path, byte[] wanted) {{ {answer} }} }}'\n")
    assert code == 1 and (pc.desktop / NAME).exists() and "removed Edge desktop" not in out, out
    _failed(out, "Edge desktop shortcut (user)", "it is still there")


def test_a_shortcut_that_a_program_can_still_write_to_is_not_removed(pc):
    """The check and the removal use one handle, which lets nobody else write or rename: it cannot be opened here."""
    before = shortcut(pc.desktop / NAME, edge())
    code, out = pc.run(f"""function Remove-AppxPackage {{ param($Package) Gone $Package
    if (-not $global:Held) {{ $global:Held = New-Object IO.FileStream({q(pc.desktop / NAME)}, [IO.FileMode]::Open,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]'ReadWrite, Delete') }} }}
""")
    assert code == 1 and (pc.desktop / NAME).read_bytes() == before, out
    _failed(out, "Edge desktop shortcut (user)", "it is still there")


def test_a_link_is_not_followed(pc):
    target = pc.tmp / "the real file.lnk"
    before = shortcut(target, edge())
    os.symlink(target, pc.desktop / NAME)
    code, out = pc.run()
    assert code == 1 and target.read_bytes() == before and (pc.desktop / NAME).is_symlink(), out
    _failed(out, "Edge desktop shortcut (user)", "it is still there")


def test_a_read_only_shortcut_is_removed_or_is_a_failure(pc):
    path = pc.desktop / NAME
    shortcut(path, edge())
    path.chmod(0o444)
    code, out = pc.run()
    if path.exists():
        path.chmod(0o666)
        assert code == 1, out
        _failed(out, "Edge desktop shortcut (user)", "it is still there")
    else:
        assert code == 0 and "removed Edge desktop shortcut (user)" in out, out


def test_a_desktop_without_the_shortcut_is_ok(pc):
    code, out = pc.run()
    assert code == 0 and out.count("it was not there") == 2 and pc.snapshot()["shortcuts"] == [], out


def test_the_arguments_of_a_shortcut_are_read_once():
    assert SCRIPT.count("$link.Arguments") == 1


# --- the taskbar ----------------------------------------------------------------------------------


@pytest.mark.parametrize("breaks", ["", "function Remove-AppxPackage { throw 'denied' }\n"])
def test_the_pins_are_saved_left_alone_and_never_called_ok(pc, breaks):
    (pc.pins / "Shop.lnk").write_bytes(b"shop")
    (pc.pins / NAME).write_bytes(b"edge")
    _, out = pc.run(breaks)
    lines = out.strip().splitlines()
    assert lines[-2].startswith("NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail or Outlook):"), out
    assert not [line for line in lines if line.startswith(("ok", "removed")) and "taskbar" in line]
    assert sorted(path.name for path in pc.pins.iterdir()) == [NAME, "Shop.lnk"]
    values = read_values(winreg.HKEY_CURRENT_USER, f"{pc.key}\\{TASKBAND}", ("Favorites",))
    assert values["Favorites"] == (b"\x00\x01pins\xff", winreg.REG_BINARY)
    taskbar = pc.snapshot()["taskbar"]
    assert sorted(taskbar["pinFiles"]) == [NAME, "Shop.lnk"]
    [favorites] = taskbar["values"]
    assert favorites["name"] == "Favorites" and favorites["kind"] == "Binary"
    assert base64.b64decode(favorites["value"]) == b"\x00\x01pins\xff"


def test_a_missing_taskbar_record_is_no_error(pc):
    powershell(f"Remove-Item {q(pc.root + chr(92) + TASKBAND)}")
    pc.pins.rmdir()
    code, out = pc.run()
    assert code == 0 and pc.snapshot()["taskbar"] == {"pinFiles": [], "values": []}, out


# --- the contract ---------------------------------------------------------------------------------


@pytest.mark.parametrize("breaks", [
    "function Get-AppxPackage { throw 'cannot read' }\n", "function Get-AppxPackage { }\n",
    "function Get-ChildItem { throw 'cannot list' }\n",
    # These two fail after the shortcut was copied and its copy was read through the shell
    "function ConvertTo-Json { throw 'no json' }\n", "function Test-Path { throw 'cannot test' }\n",
])
def test_nothing_changes_when_the_snapshot_fails(pc, breaks):
    path = pc.desktop / NAME
    before = shortcut(path, edge())
    modified = path.stat().st_mtime_ns
    code, out = pc.run(breaks)
    assert code == 1 and "no setting was changed" in out and _removed(out) == [], out
    _failed(out, "snapshot")
    # The same file before and after, each check on its own: a joined one showed the wrong difference
    after = path.read_bytes()
    assert [(at, old, new) for at, (old, new) in enumerate(zip(before, after)) if old != new] == []
    assert len(after) == len(before)
    assert path.stat().st_mtime_ns == modified
    assert pc.files() == []


def test_nothing_changes_when_the_snapshot_cannot_be_saved(pc):
    before = shortcut(pc.desktop / NAME, edge())
    blocked = pc.tmp / "a-file"
    blocked.write_text("x")
    code, out = pc.run(data=str(blocked))
    assert code == 1 and "no setting was changed" in out and _removed(out) == [], out
    assert (pc.desktop / NAME).read_bytes() == before


def test_an_unprotected_snapshot_folder_stops_the_run(pc):
    (pc.data / SNAPSHOTS).mkdir()
    code, out = pc.run()
    assert code == 1 and "no setting was changed" in out and _removed(out) == [] and pc.files() == [], out


@pytest.mark.parametrize(("mode", "text"), [("", ""), ("optimize", ""), ("cleanup", "x")])
def test_a_wrong_choice_changes_nothing(pc, mode, text):
    code, out = pc.run(mode=mode, text=text)
    assert code == 1 and "no setting was changed" in out and _removed(out) == []
    assert not list(pc.data.iterdir())


def test_a_second_run_changes_nothing_and_keeps_the_first_snapshot(pc):
    shortcut(pc.desktop / NAME, edge())
    assert pc.run()[0] == 0
    before = {path: path.read_bytes() for path in pc.files()}
    code, out = pc.run("Gone 'Microsoft.BingWeather_1.0.0.0_x64__test'; Gone 'Microsoft.ZuneMusic_1.0.0.0_x64__test'\n")
    assert code == 0 and _removed(out) == [] and "removed" not in out, out
    assert {path: path.read_bytes() for path in before} == before and len(pc.files()) == len(before) + 1


@pytest.mark.parametrize(("breaks", "code", "last"), [
    ("", 0, "RESULT: OK, 31 settings read back"),
    ("function Remove-AppxPackage { }\n", 1, "RESULT: FAILED (2): app Microsoft.BingWeather, app Microsoft.ZuneMusic")])
def test_it_works_as_the_text_of_a_shell_call(pc, breaks, code, last):
    shortcut(pc.public / NAME, edge())
    got, out = pc.run(breaks, as_text=True)
    assert got == code and out.strip().splitlines()[-1] == last, out


def _app_list(prelude: str = "") -> tuple[int, str]:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("<!-- app list -->", 1)[1].split("```powershell\n", 1)[1].split("```", 1)[0]
    result = subprocess.run(powershell_argv(prelude + block), capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120, stdin=subprocess.DEVNULL)
    return result.returncode, result.stdout + result.stderr


def test_the_skill_lists_the_apps_of_this_pc_by_their_plain_names():
    fakes = FAKES.replace("KEPT", ", ".join(q(name) for name in KEPT))
    code, out = _app_list(fakes + "function Remove-AppxPackage { throw 'read only' }\n")
    assert code == 0 and out.splitlines() == [
        "Weather (Microsoft.BingWeather)", "Media Player or Groove Music (Microsoft.ZuneMusic)",
        "2 of the listed apps are on this PC"], out


def test_the_skill_does_not_take_an_empty_package_list_for_no_apps():
    code, out = _app_list("function Get-AppxPackage { }\n")
    assert code != 0 and "are on this PC" not in out, out


def test_the_real_packages_have_the_properties_the_script_uses():
    """Read only: no package of the runner is removed."""
    out = powershell("""$ErrorActionPreference='Stop'
$ProgressPreference = 'SilentlyContinue'
$all = @(Get-AppxPackage)
$odd = @($all | Where-Object { -not $_.Name -or -not $_.PackageFullName -or $_.IsFramework -isnot [bool] -or
    $_.NonRemovable -isnot [bool] })
"$($all.Count) $($odd.Count) $((Get-Command Remove-AppxPackage).Parameters.ContainsKey('Package'))"
""")
    count, odd, has_package = out.split()
    assert int(count) > 0 and odd == "0" and has_package == "True"
