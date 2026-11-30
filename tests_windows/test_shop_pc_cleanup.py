"""The shop PC skill's cleanup.ps1 (#141, #148) in Windows PowerShell 5.1: the listed apps, the Edge desktop
shortcuts and OneDrive.

Get-AppxPackage and Remove-AppxPackage are fakes, so no app is removed from the runner. What that leaves unproven:
the real removal, its error texts and its time. One test reads the real packages, to check the properties that the
script relies on. The shortcuts are real .lnk files on two desktops of the test's own.

OneDrive is a fake profile: its folders are below the test's own folder, its registry below the test's own key, and
its processes, signature and uninstaller are fakes. No test reads or changes the runner's OneDrive. Unproven: what the
real uninstaller does, how long it takes, its exit codes, and what it leaves behind. Two parts also run for real: the
signature check, read-only, on two other programs, and the start of a locked file, on a copy of cmd.exe.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import sys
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
RUN = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL = r"Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe"
ENTRY = "HKCU\\Software\\" + UNINSTALL
ACCOUNTS = r"HKCU\Software\Microsoft\OneDrive\Accounts"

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
# OneDrive, only below the test's own folder and key
$global:UserFolders = @{ UserProfile = PROFILE; LocalApplicationData = PROFILE + '\AppData\Local'
    DesktopDirectory = PROFILE + '\Desktop'; MyDocuments = PROFILE + '\Documents'; MyPictures = PROFILE + '\Pictures' }
$global:Procs = @([pscustomobject]@{ ProcessName = 'shop' })
$global:ExitCode = 0
$global:Ends = $true
$global:SignStatus = 'Valid'
$global:Signer = 'Microsoft Corporation'
function Get-Process { $global:Procs }
function Start-Sleep { }
function Get-AuthenticodeSignature { param($LiteralPath)
    try { [IO.File]::WriteAllText($LiteralPath, 'x'); [Console]::Out.WriteLine('CHANGED') }
    catch { [Console]::Out.WriteLine('LOCKED') }
    $cert = [pscustomobject]@{ Name = $global:Signer }
    $cert | Add-Member ScriptMethod GetNameInfo { param($kind, $issuer) "$($this.Name)" }
    [pscustomobject]@{ Status = $global:SignStatus; SignerCertificate = $cert } }
function Drop-Entry { Remove-Item 'ROOT\ENTRY' -Recurse }
function Drop-Program { [IO.Directory]::Delete((PROFILE + '\AppData\Local\Microsoft\OneDrive'), $true) }
function Drop-Process { $global:Procs = @() }
function Drop-Autostart { Remove-ItemProperty 'ROOT\RUN' OneDrive }
function Uninstall { Drop-Entry; Drop-Program; Drop-Process; Drop-Autostart }
function Start-Process { param($FilePath, $ArgumentList, [switch]$PassThru)
    [Console]::Out.WriteLine("START <$FilePath> <$ArgumentList>")
    $process = [pscustomobject]@{ Handle = 1; ExitCode = $global:ExitCode }
    $process | Add-Member ScriptMethod WaitForExit { param($ms) [Console]::Out.WriteLine("WAIT $ms")
        if ($global:Ends) { Uninstall }
        $global:Ends } -PassThru }
"""


class Pc:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data, self.desktop, self.public, self.appdata = (
            tmp_path / name for name in ("ProgramData", "Desktop", "Public Desktop", "AppData"))
        self.pins = self.appdata / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
        self.profile = tmp_path / "Some User"
        self.local = self.profile / "AppData" / "Local" / "Microsoft" / "OneDrive"
        for folder in (self.data, self.desktop, self.public, self.pins, self.profile):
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
        real = "[Environment]::GetFolderPath($Name, 'DoNotVerify')"
        assert script.count(real) == 1
        script = script.replace(real, "$global:UserFolders[$Name]")
        fakes = self.fakes() + breaks + "\n"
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

    def fakes(self) -> str:
        text = FAKES.replace("KEPT", ", ".join(q(name) for name in KEPT)).replace("PROFILE", q(self.profile))
        return text.replace("ROOT\\ENTRY", f"{self.root}\\{ENTRY}").replace("ROOT\\RUN", f"{self.root}\\{RUN}")

    @property
    def setup(self) -> Path:
        return self.local / "24.101.0521.0001" / "OneDriveSetup.exe"

    def onedrive(self, command: str = "", kind: int = winreg.REG_SZ) -> None:
        """A fake OneDrive of this fake user. *command* = its uninstall command, %s = the uninstaller's path."""
        self.setup.parent.mkdir(parents=True)
        self.setup.write_bytes(b"fake setup")
        (self.local / "OneDrive.exe").write_bytes(b"fake")
        text = command or "%s  /uninstall"
        self.set(ENTRY, {"UninstallString": (text.replace("%s", str(self.setup)), kind)})
        self.set(RUN, {"OneDrive": ("x", winreg.REG_SZ)})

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
    assert re.search(r"RESULT: OK, 32 settings read back\s*\Z", out), out  # 21 apps, 8 kept apps, 2 desktops, OneDrive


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


# --- OneDrive -------------------------------------------------------------------------------------


ONEDRIVE_OPEN = "$global:Procs += [pscustomobject]@{ ProcessName = 'OneDrive' }\n"
NOT_OURS = "so it was not uninstalled: ask the owner"


def test_no_onedrive_is_ok(pc):
    code, out = pc.run()
    assert code == 0 and "ok OneDrive: it was not installed" in out and "START" not in out, out


@pytest.mark.parametrize("exit_code", [0, -2147219813])
@pytest.mark.parametrize("command", [
    "%s /uninstall", "%s  /uninstall", '"%s" /uninstall', '"%s"   /uninstall'])
def test_onedrive_is_uninstalled_and_what_is_left_decides_not_the_exit_code(pc, command, exit_code):
    pc.onedrive(command)
    # A leftover UserFolder is not a sign-in
    pc.set(ACCOUNTS + r"\Personal", {"UserFolder": (str(pc.profile / "OneDrive"), winreg.REG_SZ)})
    (pc.profile / "OneDrive" / "sub").mkdir(parents=True)
    (pc.profile / "OneDrive" / "sub" / "file.txt").write_text("stays")
    setup = pc.setup
    code, out = pc.run(ONEDRIVE_OPEN + f"$global:ExitCode = {exit_code}\n")
    assert code == 0 and "removed OneDrive" in out, out
    assert out.count("START") == 1 and f"START <{setup}> </uninstall>" in out and "LOCKED" in out, out
    assert "CHANGED" not in out
    assert f"info: the OneDrive uninstaller ended with exit code {exit_code}" in out
    assert "info: OneDrive folders: 1, entries before: 2, after: 2" in out
    assert (pc.profile / "OneDrive" / "sub" / "file.txt").read_text() == "stays" and not setup.exists()
    saved = pc.snapshot()["oneDrive"]
    assert saved["left"] == ["the uninstall entry", "OneDrive.exe", "the process", "the autostart"]
    assert saved["problem"] == "" and saved["autostart"]["value"] == "x"
    assert saved["entry"]["value"].endswith("/uninstall") and saved["folders"][0]["entries"] == 2
    assert str(pc.profile / "OneDrive") not in out


@pytest.mark.parametrize("exit_code", [0, -2147219813])
@pytest.mark.parametrize(("keeps", "says"), [
    ("Drop-Entry", "the uninstall entry"), ("Drop-Program", "OneDrive.exe"), ("Drop-Process", "the process"),
    ("Drop-Autostart", "the autostart")])
def test_anything_that_is_left_is_a_failure_also_with_exit_code_0(pc, keeps, says, exit_code):
    pc.onedrive()
    code, out = pc.run(f"{ONEDRIVE_OPEN}function {keeps} {{ }}\n$global:ExitCode = {exit_code}\n")
    assert code == 1 and "removed OneDrive" not in out and out.count("START") == 1, out
    _failed(out, "OneDrive", f"still there: {says}")


def test_what_goes_away_a_little_later_is_waited_for(pc):
    pc.onedrive()
    code, out = pc.run(ONEDRIVE_OPEN + "function Drop-Process { }\n"
                       "function Start-Sleep { $global:Procs = @() }\n")
    assert code == 0 and "removed OneDrive" in out, out


@pytest.mark.parametrize("account", [r"\Personal", r"\Business1", r"\Business1\Deeper", ""])
@pytest.mark.parametrize("name", ["UserEmail", "UserCID"])
def test_a_signed_in_account_is_never_removed(pc, account, name):
    pc.onedrive()
    pc.set(ACCOUNTS + account, {name: ("private-value", winreg.REG_SZ)})
    code, out = pc.run()
    assert code == 1 and "START" not in out and pc.setup.exists() and "private-value" not in out, out
    _failed(out, "OneDrive", "signed in", NOT_OURS, "still there: the uninstall entry")
    assert len(_removed(out)) == 2  # the apps are


def test_an_account_that_signs_in_during_the_run_stops_the_uninstall(pc):
    pc.onedrive()
    key = q(f"{pc.root}\\{ACCOUNTS}\\Personal")
    code, out = pc.run(f"function Remove-AppxPackage {{ param($Package) Gone $Package\n"
                       f"New-Item {key} -Force | Out-Null; Set-ItemProperty {key} UserCID 'x' }}\n")
    assert code == 1 and "START" not in out, out
    _failed(out, "OneDrive", "signed in", NOT_OURS)


@pytest.mark.parametrize("name", ["DesktopDirectory", "MyDocuments", "MyPictures"])
@pytest.mark.parametrize("where", ["OneDrive", "OneDrive - Example", r"Synced\Deeper"])
def test_desktop_documents_or_pictures_in_onedrive_stop_it(pc, name, where):
    pc.onedrive()
    if where.startswith("Synced"):  # only the account's folder says that it belongs to OneDrive
        pc.set(ACCOUNTS + r"\Personal", {"UserFolder": (str(pc.profile / "Synced") + "\\", winreg.REG_SZ)})
    code, out = pc.run(f"$global:UserFolders['{name}'] = {q(pc.profile / where / 'Folder')}\n")
    assert code == 1 and "START" not in out and pc.profile.name not in out, out
    _failed(out, "OneDrive", "inside OneDrive", NOT_OURS)


@pytest.mark.parametrize("command", [
    "%s", "%s /uninstall ", " %s /uninstall", "%s/uninstall", "%s /Uninstall", "%s /uninstall /silent",
    '"%s /uninstall', '%s" /uninstall', '"%s /uninstall"', "%s\t/uninstall", "%s /allusers /uninstall",
    "cmd.exe /c %s /uninstall", r"C:\Windows\SysWOW64\OneDriveSetup.exe /uninstall",
    r"LOCAL\OneDriveSetup.exe /uninstall", r"LOCAL\24.1\x\OneDriveSetup.exe /uninstall",
    r"LOCAL\24.1\..\OneDriveSetup.exe /uninstall", r"LOCAL\..\OneDriveSetup.exe /uninstall",
    r"LOCAL\24.1\Other.exe /uninstall", "%s /uninstall\n"])
def test_another_uninstall_command_is_never_run(pc, command):
    pc.onedrive(command.replace("LOCAL", str(pc.local)))
    code, out = pc.run()
    assert code == 1 and "START" not in out and pc.setup.exists(), out
    _failed(out, "OneDrive", "uninstall command", NOT_OURS)


def test_an_uninstall_command_with_a_variable_is_never_run(pc):
    pc.onedrive(kind=winreg.REG_EXPAND_SZ)
    code, out = pc.run()
    assert code == 1 and "START" not in out, out
    _failed(out, "OneDrive", "uninstall command", NOT_OURS)


def test_a_missing_uninstaller_or_entry_is_a_failure(pc):
    pc.onedrive()
    pc.setup.unlink()
    code, out = pc.run()
    assert code == 1 and "START" not in out, out
    _failed(out, "OneDrive", "its uninstaller is not there", NOT_OURS)
    powershell(f"Remove-Item {q(pc.root + chr(92) + ENTRY)} -Recurse")
    code, out = pc.run()
    assert code == 1 and "START" not in out, out
    _failed(out, "OneDrive", "uninstall command", NOT_OURS, "still there: OneDrive.exe, the autostart")


@pytest.mark.parametrize("user", [True, False])
@pytest.mark.parametrize("key", ["HKLM\\SOFTWARE\\" + UNINSTALL, "HKLM\\SOFTWARE\\WOW6432Node\\" + UNINSTALL])
def test_an_installation_for_all_users_is_refused(pc, key, user):
    if user:
        pc.onedrive()
    pc.set(key, {"UninstallString": ("x", winreg.REG_SZ)})
    code, out = pc.run()
    assert code == 1 and "START" not in out and "it was not installed" not in "".join(
        line for line in out.splitlines() if "OneDrive" in line), out
    _failed(out, "OneDrive", "for all users", NOT_OURS)


@pytest.mark.parametrize(("breaks", "says"), [
    ("$global:SignStatus = 'NotSigned'", "NotSigned"), ("$global:SignStatus = 'HashMismatch'", "HashMismatch"),
    ("$global:SignStatus = 'UnknownError'", "UnknownError"), ("$global:Signer = 'Example Ltd'", "somebody else"),
    ("$global:Signer = 'Microsoft Corporation Ltd'", "somebody else"), ("$global:Signer = $null", "somebody else"),
    ("function Get-AuthenticodeSignature { throw 'cannot check' }", "cannot check"),
    ("function Get-AuthenticodeSignature { }", "signature")])
def test_an_uninstaller_without_a_valid_microsoft_signature_is_never_run(pc, breaks, says):
    pc.onedrive()
    code, out = pc.run(breaks + "\n")
    assert code == 1 and "START" not in out and pc.setup.exists(), out
    _failed(out, "OneDrive", says, "still there: the uninstall entry")


CLOCK = ("$global:Clock = 0\nfunction Get-Date { param($Format) if ($Format) { return 'now' }\n"
         "([datetime]'2026-01-01').AddSeconds($global:Clock) }\n")


def test_onedrive_is_not_started_late(pc):
    pc.onedrive()
    code, out = pc.run(CLOCK + "function Remove-AppxPackage { param($Package) Gone $Package; $global:Clock += 51 }\n")
    assert code == 1 and "START" not in out, out
    _failed(out, "OneDrive", "not tried", "still there")


def test_the_uninstaller_gets_only_the_time_that_is_left_and_is_never_stopped(pc):
    pc.onedrive()
    code, out = pc.run(CLOCK + "$global:Ends = $false\n"
                       "function Remove-AppxPackage { param($Package) Gone $Package; $global:Clock += 40 }\n")
    assert code == 1 and "WAIT 70000" in out and "ended with exit code" not in out, out  # until 150 s
    _failed(out, "OneDrive", "had not ended", "still there: the uninstall entry")


def test_a_start_that_fails_is_a_failure_that_is_read_back(pc):
    pc.onedrive()
    code, out = pc.run("function Start-Process { throw 'cannot start' }\n")
    assert code == 1, out
    _failed(out, "OneDrive", "cannot start", "still there")


def test_an_exit_code_that_cannot_be_read_is_unknown(pc):
    pc.onedrive()
    code, out = pc.run("$global:ExitCode = $null\n")
    assert code == 0 and "ended with exit code unknown" in out, out


@pytest.mark.parametrize("change", [
    "[IO.File]::Delete((PROFILE + '\\OneDrive\\file.txt'))", "[IO.Directory]::Delete((PROFILE + '\\OneDrive'), $true)"])
def test_a_changed_onedrive_folder_is_a_failure(pc, change):
    pc.onedrive()
    (pc.profile / "OneDrive").mkdir()
    (pc.profile / "OneDrive" / "file.txt").write_text("x")
    code, out = pc.run(f"function Drop-Process {{ {change.replace('PROFILE', q(pc.profile))}; $global:Procs = @() }}\n")
    assert code == 1 and "removed OneDrive" not in out and "info: OneDrive folders: 1, entries before: 1" in out, out
    _failed(out, "OneDrive", "its folders changed")


def test_folders_that_take_too_long_to_count_stop_it(pc):
    pc.onedrive()
    (pc.profile / "OneDrive - Example").mkdir()
    code, out = pc.run(CLOCK + "function Get-AppxPackage { if (-not $global:Clock) { $global:Clock = 61 }\n"
                       "$global:Apps.ToArray() }\n")
    assert code == 1 and "START" not in out and len(_removed(out)) == 2, out
    _failed(out, "OneDrive", "could not be counted", NOT_OURS)


def test_the_real_signature_check_on_a_locked_file():
    """Read only, on Edge (Microsoft) and this Python (not Microsoft, signed or not). The check starts neither."""
    start, end = "function Get-SignatureProblem", "function Initialize-FileClass"
    assert SCRIPT.count(start) == SCRIPT.count(end) == 1
    helper = SCRIPT[SCRIPT.index(start):SCRIPT.index(end)]
    out = powershell("$ErrorActionPreference='Stop'\n" + helper + f"""
foreach ($file in {q(edge())}, {q(Path(sys.base_prefix) / 'python.exe')}) {{
    $held = [IO.File]::Open($file, 'Open', 'Read', 'Read')
    try {{ "<$(Get-SignatureProblem $file)>" }} finally {{ $held.Dispose() }}
}}""")
    good, other = out.splitlines()
    assert good == "<>" and ("somebody else" in other or "signature of its uninstaller is" in other), out


def test_a_locked_program_really_starts_and_its_exit_code_is_read(tmp_path):
    """The same calls as in the script, on a copy of cmd.exe in the test's own folder."""
    start, end = "        $lock = [IO.File]::Open", "        $oneDrive.exitCode = 'unknown'"
    assert SCRIPT.count(start) == SCRIPT.count(end) == 1
    calls = SCRIPT[SCRIPT.index(start):SCRIPT.index(end)]
    for old, new in {"-ArgumentList '/uninstall'": "-ArgumentList '/c exit -2147219813'",
                     "$problem = Get-SignatureProblem $setup":
                     "$problem = ''; try { [IO.File]::WriteAllText($setup, 'x'); 'CHANGED' } catch { 'LOCKED' }",
                     "(150 - (Get-Age))": "60"}.items():
        assert calls.count(old) == 1, old
        calls = calls.replace(old, new)
    path = tmp_path / "copied program.exe"
    out = powershell(f"""$ErrorActionPreference='Stop'
$oneDrive = @{{}}
$setup = {q(path)}
[IO.File]::Copy((Join-Path $env:SystemRoot 'System32\\cmd.exe'), $setup)
{calls}
"$($process.ExitCode) $($oneDrive.ran)"
[IO.File]::Delete($setup)""")
    assert out.splitlines() == ["LOCKED", "-2147219813 True"] and not path.exists()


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
    ("", 0, "RESULT: OK, 32 settings read back"),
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
    fakes = FAKES.split("# OneDrive, only", 1)[0].replace("KEPT", ", ".join(q(name) for name in KEPT))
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
