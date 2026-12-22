"""The shop PC skill's onedrive.ps1 (#148) in Windows PowerShell 5.1: the checks, the uninstall, and later runs.

OneDrive is a fake profile: its folders are below the test's own folder, its registry below the test's own key, and
its processes, scheduled tasks, signature and uninstaller are fakes. No test reads or changes the runner's OneDrive.
Unproven: what the real uninstaller does, how long it takes, its exit codes, and what it leaves behind.

These parts are real: the signature check (read-only, on other programs), a process's owner, and the start of a locked
program through run_child: its exit code, a normal end of the script, and a call that times out. The programs are
copies of cmd.exe in the test's own folder. They count to a fixed number, and each test ends its own.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
import winreg
from pathlib import Path

import psutil
import pytest
from shop_pc_harness import powershell, q, redirect, settings_script, write_values

from remoteos.platform.command import powershell_argv, run_child

SCRIPT = settings_script("onedrive.ps1", "onedrive")
SNAPSHOTS = "remoteos-shop-pc-snapshots"
RUN = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL = r"Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe"
ENTRY = "HKCU\\Software\\" + UNINSTALL
ACCOUNTS = r"HKCU\Software\Microsoft\OneDrive\Accounts"
# The script's own helpers come after the fakes, so a test's version of one goes in here
HELPERS_END = "# --- 1. The checks"

FAKES = r"""
$global:UserFolders = @{ UserProfile = PROFILE; LocalApplicationData = PROFILE + '\AppData\Local'
    DesktopDirectory = PROFILE + '\Desktop'; MyDocuments = PROFILE + '\Documents'; MyPictures = PROFILE + '\Pictures' }
$global:Mine = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$global:Procs = @()
$global:TaskNames = @()
$global:Returned = 0
$global:Ends = $true
$global:Clock = 0
$global:SignStatus = 'Valid'
$global:Signer = 'Microsoft Corporation'
function New-FakeProcess($Name, $Owner) { [pscustomobject]@{ Name = $Name; Owner = $Owner; ProcessId = 4242 } }
function Get-CimInstance { param($ClassName, $Filter)
    if ($Filter -like 'ProcessId*') { $global:Procs | Where-Object { $Filter -eq "ProcessId=$($_.ProcessId)" } }
    else { $global:Procs | Where-Object { $Filter -like "*Name='$($_.Name)'*" } } }
function Invoke-CimMethod { param($InputObject, $MethodName) [pscustomobject]@{ Sid = $InputObject.Owner } }
# Task Scheduler's COM objects, one folder: the reader itself is tested with optimize.ps1
function New-FakeTaskList($Items) {
    $list = [pscustomobject]@{ Items = @($Items); Count = @($Items).Count }
    $list | Add-Member ScriptMethod Item { param($n) $this.Items[$n - 1] } -PassThru }
function New-FakeTaskRoot {
    $root = [pscustomobject]@{ Path = '\' }
    $root | Add-Member ScriptMethod GetFolders { param($flags) New-FakeTaskList @() }
    $root | Add-Member ScriptMethod GetTasks { param($flags)
        New-FakeTaskList @($global:TaskNames | ForEach-Object {
            [pscustomobject]@{ Name = $_; Path = "\$_"; Enabled = $true; State = 3 } }) } -PassThru }
function Start-Sleep { }
function Stop-Process { throw 'nothing is stopped' }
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
function Drop-Tasks { $global:TaskNames = @() }
function Uninstall { Drop-Entry; Drop-Program; Drop-Process; Drop-Autostart; Drop-Tasks }
function Start-Process { param($FilePath, $ArgumentList, [switch]$PassThru)
    [Console]::Out.WriteLine("START <$FilePath> <$ArgumentList>")
    $process = [pscustomobject]@{ Handle = 1; ExitCode = $global:Returned }
    $process | Add-Member ScriptMethod WaitForExit { param($ms) [Console]::Out.WriteLine("WAIT $ms")
        if ($global:Ends) { Uninstall }
        $global:Ends } -PassThru }
"""


class Pc:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data, self.profile = tmp_path / "ProgramData", tmp_path / "Some User"
        self.local = self.profile / "AppData" / "Local" / "Microsoft" / "OneDrive"
        self.folder = self.profile / "OneDrive"
        self.setup = self.local / "26.101.0521.0001" / "OneDriveSetup.exe"
        for folder in (self.data, self.profile):
            folder.mkdir()
        self.set("HKCU", {})

    def set(self, path: str, values: dict) -> None:
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}"))
        write_values(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}", values)

    def install(self, command: str = "", kind: int = winreg.REG_SZ) -> None:
        """A fake OneDrive of this fake user. *command* = its uninstall command, %s = the uninstaller's path."""
        self.setup.parent.mkdir(parents=True)
        self.setup.write_bytes(b"fake setup")
        (self.local / "OneDrive.exe").write_bytes(b"fake")
        self.set(ENTRY, {"UninstallString": ((command or "%s  /uninstall").replace("%s", str(self.setup)), kind)})
        self.set(RUN, {"OneDrive": ("x", winreg.REG_SZ)})

    def files(self, *names: str) -> None:
        self.folder.mkdir(exist_ok=True)
        for name in names:
            (self.folder / name).write_text("stays")

    def run(self, breaks: str = "", helpers: str = "", mode: str = "onedrive", text: str = "",
            as_text: bool = False) -> tuple[int, str]:
        script = redirect(settings_script("onedrive.ps1", mode, text), self.root)
        real = "[Environment]::GetFolderPath($Name, 'DoNotVerify')"
        assert script.count(real) == script.count(HELPERS_END) == 1
        ours = "function Get-Age { $global:Clock }\nfunction Get-TaskRoot { New-FakeTaskRoot }\n"
        script = script.replace(real, "$global:UserFolders[$Name]").replace(HELPERS_END, ours + helpers + HELPERS_END)
        fakes = FAKES.replace("PROFILE", q(self.profile)).replace("ROOT\\ENTRY", f"{self.root}\\{ENTRY}").replace(
            "ROOT\\RUN", f"{self.root}\\{RUN}") + breaks + "\n"
        path = self.tmp / "run.ps1"
        path.write_text(fakes + script, encoding="utf-8-sig")
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
        if as_text:
            (self.tmp / "fakes.ps1").write_text(fakes, encoding="utf-8")
            argv = powershell_argv(
                f". ([ScriptBlock]::Create([IO.File]::ReadAllText({q(self.tmp / 'fakes.ps1')})))\n" + script)
        result = subprocess.run(argv, capture_output=True, text=True, encoding="oem", timeout=180,
                                stdin=subprocess.DEVNULL, env={**os.environ, "ProgramData": str(self.data)})
        return result.returncode, result.stdout + result.stderr

    def saved(self, pattern: str = "*") -> list[Path]:
        return sorted((self.data / SNAPSHOTS).glob(pattern))


@pytest.fixture
def pc(tmp_path):
    case = Pc(tmp_path)
    try:
        yield case
    finally:
        powershell(f"$ErrorActionPreference='Stop'; Remove-Item {q(case.root)} -Recurse")


OURS = "$global:Procs = @(New-FakeProcess 'OneDrive.exe' $global:Mine)\n"


def _refused(pc, out: str, *says: str) -> None:
    """Nothing was started or changed, and this run left no file."""
    last = out.strip().splitlines()
    assert last[-1] == "RESULT: FAILED (1): OneDrive" and "no setting was changed" in last[-2], out
    assert "START" not in out and "CHANGED" not in out and all(text in last[-2] for text in says), out
    assert pc.profile.name not in out and pc.saved("*.json") == [], out


# --- one run ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("as_text", [False, True])
def test_no_onedrive_is_ok(pc, as_text):
    code, out = pc.run(as_text=as_text)
    assert code == 0 and "ok OneDrive: it was not installed" in out and "START" not in out, out
    assert out.strip().splitlines()[-1] == "RESULT: OK, 1 settings read back" and pc.saved("*.json") == []


@pytest.mark.parametrize("exit_code", [0, -2147219813])
@pytest.mark.parametrize("command", [
    "%s /uninstall", '"%s" /uninstall', "%s  /uninstall", "%s  /uninstall ", '"%s"  /uninstall ', '"%s" /uninstall   ',
    # Newer builds (seen 10.12.2026: with quotes and two spaces)
    '"%s"  /uninstall  /removeonedrive', "%s /uninstall /removeonedrive", '"%s" /uninstall   /removeonedrive  '])
def test_it_is_uninstalled_and_what_is_left_decides_not_the_exit_code(pc, command, exit_code):
    pc.install(command)
    pc.set(ACCOUNTS + r"\Personal", {"UserFolder": (str(pc.folder), winreg.REG_SZ)})  # a leftover, not a sign-in
    (pc.folder / "sub").mkdir(parents=True)
    (pc.folder / "sub" / "file.txt").write_text("stays")
    code, out = pc.run(OURS + f"$global:Returned = {exit_code}\n")
    assert code == 0 and "removed OneDrive" in out and out.count("START") == 1, out
    registered = command[command.index("/uninstall"):].rstrip()
    assert f"START <{pc.setup}> <{registered}>" in out and "LOCKED" in out and "CHANGED" not in out
    assert f"info: the OneDrive uninstaller ended with exit code {exit_code}" in out
    assert out.strip().splitlines()[-1] == "RESULT: OK, 3 settings read back"
    assert (pc.folder / "sub" / "file.txt").read_text() == "stays" and not pc.setup.exists()
    [snapshot] = pc.saved("onedrive-*.json")
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    assert data["left"] == ["the uninstall entry", "OneDrive.exe", "the autostart", "the process"]
    assert data["folders"] == [{"path": str(pc.folder), "entries": 2}] and len(data["times"]) == 3
    assert data["user"] == powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    assert data["user"] not in out
    assert [path.name for path in pc.saved(snapshot.name + ".*")] == [snapshot.name + ".done"]
    assert str(pc.folder) not in out


@pytest.mark.parametrize("exit_code", [0, -2147219813])
@pytest.mark.parametrize(("keeps", "says"), [
    ("Drop-Entry", "the uninstall entry"), ("Drop-Program", "OneDrive.exe"), ("Drop-Process", "the process"),
    ("Drop-Autostart", "the autostart")])
def test_anything_that_is_left_is_a_failure_also_with_exit_code_0(pc, keeps, says, exit_code):
    pc.install()
    code, out = pc.run(f"{OURS}function {keeps} {{ }}\n$global:Returned = {exit_code}\n")
    assert code == 1 and "removed OneDrive" not in out and f"FAILED OneDrive: still there: {says}" in out, out
    assert out.strip().splitlines()[-1] == "RESULT: FAILED (1): OneDrive" and pc.saved("*.done") == []


def test_an_uninstaller_that_still_runs_at_the_end_is_a_failure(pc):
    pc.install()
    code, out = pc.run("function Drop-Process { $global:Procs = @(New-FakeProcess 'OneDriveSetup.exe' 'x') }\n")
    assert code == 1 and "FAILED OneDrive: still there: OneDriveSetup.exe" in out and pc.saved("*.done") == [], out


REST = "OneDriveStandaloneUpdater.exe"
SYNC = "OneDrive.Sync.Service.exe"
KEEP_FILES = r"""function Drop-Program {
    foreach ($one in [IO.Directory]::GetFiles((PROFILE + '\AppData\Local\Microsoft\OneDrive'), '*', 'AllDirectories')) {
        if ('KEPT' -ne [IO.Path]::GetFileName($one)) { [IO.File]::Delete($one) } } }
"""


def _newer(pc) -> None:
    """The newer build: its command, its two other programs, and (with NEWER) its process and tasks."""
    pc.install('"%s"  /uninstall  /removeonedrive')
    (pc.local / REST).write_bytes(b"fake")
    (pc.setup.parent / SYNC).write_bytes(b"fake")


NEWER = OURS + f"""$global:Procs += New-FakeProcess '{SYNC}' $global:Mine
$global:TaskNames = "OneDrive Reporting Task-$global:Mine", "OneDrive Standalone Update Task-$global:Mine", 'Other'
"""


def test_the_newer_build_is_removed_when_nothing_of_it_is_left(pc):
    _newer(pc)
    code, out = pc.run(NEWER)
    assert code == 0 and "removed OneDrive" in out and len(pc.saved("*.done")) == 1, out


@pytest.mark.parametrize(("keeps", "says"), [
    (KEEP_FILES.replace("KEPT", REST), f"the file {REST}"), (KEEP_FILES.replace("KEPT", SYNC), f"the file {SYNC}"),
    (f"function Drop-Process {{ $global:Procs = @(New-FakeProcess '{SYNC}' $global:Mine) }}\n", f"the process {SYNC}"),
    (f"function Drop-Process {{ $global:Procs = @(New-FakeProcess '{REST}' $global:Mine) }}\n", f"the process {REST}"),
    ("function Drop-Tasks { $global:TaskNames = @($global:TaskNames[0]) }\n", "the task OneDrive Reporting"),
    ("function Drop-Tasks { $global:TaskNames = @($global:TaskNames[1]) }\n", "the task OneDrive Standalone Update"),
    # Nothing says whose it is
    ("function Drop-Tasks { $global:TaskNames = @('OneDrive Standalone Update Task v2') }\n",
     "the task OneDrive Standalone Update (account unknown)")])
def test_what_the_newer_build_leaves_behind_is_named_and_a_run_after_its_removal_is_ok(pc, keeps, says):
    _newer(pc)
    pc.files("a")
    code, out = pc.run(NEWER + keeps.replace("PROFILE", q(pc.profile)))
    assert code == 1 and f"FAILED OneDrive: still there: {says}. " in out and "step 6e (b)" in out, out
    assert "S-1-5" not in out and pc.saved("*.done") == [], out
    [snapshot] = pc.saved("onedrive-*.json")
    for left in (pc.local / REST, pc.setup.parent / SYNC):  # by hand
        left.unlink(missing_ok=True)
    code, out = pc.run()
    assert code == 0 and "removed OneDrive" in out and "START" not in out, out
    assert pc.saved("onedrive-*.json") == [snapshot] and len(pc.saved("*.done")) == 1


def test_only_leftovers_and_no_uninstall_entry_are_named_and_not_an_ok(pc):
    # An earlier uninstall by hand: there is no first snapshot
    pc.local.mkdir(parents=True)
    (pc.local / REST).write_bytes(b"fake")
    code, out = pc.run("$global:TaskNames = @(\"OneDrive Reporting Task-$global:Mine\")\n")
    assert code == 1
    left = f"the file {REST}, the task OneDrive Reporting"
    _refused(pc, out, "its uninstall command is missing", left, "step 6e (b)")


def test_what_belongs_to_another_user_or_to_everybody_does_not_count(pc):
    code, out = pc.run(f"$global:Procs = @('{SYNC}', '{REST}' | ForEach-Object {{ New-FakeProcess $_ 'S-1-5-21-1' }})\n"
                       "$global:TaskNames = 'OneDrive Reporting Task-S-1-5-21-1', "
                       "'OneDrive Standalone Update Task-S-1-5-21-1', 'OneDrive Per-Machine Standalone Update Task', "
                       "'My OneDrive Reporting Task'\n")
    assert code == 0 and "it was not installed" in out, out


@pytest.mark.parametrize("name", [SYNC, REST])
def test_a_newer_program_of_an_unknown_user_is_a_failure(pc, name):
    pc.install()
    code, out = pc.run(f"function Drop-Process {{ $global:Procs = @(New-FakeProcess '{name}' $null) }}\n")
    assert code == 1 and "still there: a process of an unknown user" in out, out


def test_tasks_that_cannot_be_read_stop_it_and_the_error_is_not_printed(pc):
    pc.install()
    code, out = pc.run(helpers="function Get-TaskRoot { throw 'PRIVATE-MARKER' }\n")
    assert code == 1 and "PRIVATE-MARKER" not in out, out
    _refused(pc, out, "the scheduled tasks could not be read")


def test_what_goes_away_a_little_later_is_waited_for(pc):
    pc.install()
    code, out = pc.run(OURS + "function Drop-Process { }\nfunction Start-Sleep { $global:Procs = @() }\n")
    assert code == 0 and "removed OneDrive" in out, out


def test_a_process_of_another_user_is_left_alone_but_an_unknown_owner_is_a_failure(pc):
    code, out = pc.run("$global:Procs = @(New-FakeProcess 'OneDrive.exe' 'S-1-5-21-1')\n")
    assert code == 0 and "it was not installed" in out, out
    pc.install()
    code, out = pc.run("function Drop-Process { $global:Procs = @(New-FakeProcess 'OneDrive.exe' $null) }\n")
    assert code == 1 and "still there: a process of an unknown user" in out, out


@pytest.mark.parametrize("answer", ["[pscustomobject]@{ Sid = $null }", "throw 'not found'"])
@pytest.mark.parametrize("gone", [True, False])
def test_a_process_without_an_owner_is_ignored_only_when_it_is_really_gone(pc, gone, answer):
    end = "$global:Procs = @()" if gone else ""
    code, out = pc.run("$global:Procs = @(New-FakeProcess 'OneDrive.exe' 'S-1-5-21-1')\n"
                       f"function Invoke-CimMethod {{ {end}\n{answer} }}\n")
    if gone:
        assert code == 0 and "it was not installed" in out, out
    else:
        assert code == 1
        _refused(pc, out)


def test_a_second_look_that_fails_does_not_prove_that_a_process_is_gone(pc):
    code, out = pc.run("function Invoke-CimMethod { }\nfunction Get-CimInstance { param($ClassName, $Filter)\n"
                       "if ($Filter -like 'ProcessId*') { throw 'cannot look again' }\n"
                       "New-FakeProcess 'OneDrive.exe' $null }\n")
    assert code == 1
    _refused(pc, out, "cannot look again")


def test_processes_that_cannot_be_listed_stop_it(pc):
    pc.install()
    code, out = pc.run("function Get-CimInstance { throw 'cannot list' }\n")
    assert code == 1
    _refused(pc, out, "cannot list")


# --- what stops it ------------------------------------------------------------------------------------


@pytest.mark.parametrize("account", [r"\Personal", r"\Business1", r"\Business1\Deeper", ""])
@pytest.mark.parametrize("name", ["UserEmail", "UserCID", "cid"])
def test_an_account_that_may_be_signed_in_stops_it(pc, account, name):
    pc.install()
    pc.set(ACCOUNTS + account, {name: ("private-value", winreg.REG_SZ)})
    code, out = pc.run()
    assert code == 1 and "private-value" not in out
    _refused(pc, out, "may be signed in")


def test_an_account_that_signs_in_during_the_checks_stops_it(pc):
    pc.install()
    key = q(f"{pc.root}\\{ACCOUNTS}\\Personal")
    code, out = pc.run(helpers=f"function Get-SignatureProblem {{ New-Item {key} -Force | Out-Null\n"
                               f"Set-ItemProperty {key} UserCID 'x' }}\n")
    assert code == 1
    _refused(pc, out, "may be signed in")


@pytest.mark.parametrize("name", ["DesktopDirectory", "MyDocuments", "MyPictures"])
@pytest.mark.parametrize("where", ["OneDrive", "OneDrive - Example", r"Synced\Deeper"])
def test_desktop_documents_or_pictures_in_onedrive_stop_it(pc, name, where):
    pc.install()
    if where.startswith("Synced"):  # only the account's folder says that it belongs to OneDrive
        pc.set(ACCOUNTS + r"\Personal", {"UserFolder": (str(pc.profile / "Synced") + "\\", winreg.REG_SZ)})
    code, out = pc.run(f"$global:UserFolders['{name}'] = {q(pc.profile / where / 'Folder')}\n")
    assert code == 1
    _refused(pc, out, "inside OneDrive")


@pytest.mark.parametrize("where", ["documents", "above documents", "onedrive", "setup"])
def test_a_link_on_the_way_stops_it(pc, where):
    pc.install()
    real = pc.profile / "Elsewhere"
    (real / "Documents").mkdir(parents=True)
    breaks = ""
    if where == "documents":
        os.symlink(real / "Documents", pc.profile / "Documents", target_is_directory=True)
    elif where == "above documents":
        os.symlink(real, pc.profile / "Link", target_is_directory=True)
        breaks = f"$global:UserFolders.MyDocuments = {q(pc.profile / 'Link' / 'Documents')}\n"
    elif where == "onedrive":
        os.symlink(real, pc.folder, target_is_directory=True)
    else:
        pc.setup.parent.rename(real / "version")
        os.symlink(real / "version", pc.setup.parent, target_is_directory=True)
    code, out = pc.run(breaks)
    assert code == 1
    _refused(pc, out, "a folder is a link")


@pytest.mark.parametrize("folder", [r"C:\USERSX~1\Docs", "relative\\path"])
def test_a_folder_name_that_is_not_the_full_one_stops_it(pc, folder):
    pc.install()
    pc.set(ACCOUNTS + r"\Personal", {"UserFolder": (folder, winreg.REG_SZ)})
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "full name")


@pytest.mark.parametrize("inside", ["link", r"normal\deeper\link"])
def test_a_link_or_cloud_folder_inside_onedrive_stops_it(pc, inside):
    # Windows marks both with the same flag, and what is inside one would not be counted
    pc.install()
    (pc.folder / inside).parent.mkdir(parents=True)
    (pc.tmp / "other").mkdir()
    os.symlink(pc.tmp / "other", pc.folder / inside, target_is_directory=True)
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "a folder is a link or cloud folder")


def test_a_link_or_cloud_folder_that_appears_during_the_run_is_no_ok(pc):
    pc.install()
    pc.files("a")
    (pc.tmp / "other").mkdir()
    link = f"New-Item -ItemType Junction -Path {q(pc.folder / 'b')} -Target {q(pc.tmp / 'other')} | Out-Null"
    code, out = pc.run(f"function Drop-Process {{ [IO.File]::Delete({q(pc.folder / 'a')}); {link} }}\n")
    assert code == 1 and "FAILED OneDrive folders: could not be read back: a folder is a link or cloud" in out, out
    assert pc.saved("*.done") == []


@pytest.mark.parametrize("command", [
    "%s", " %s /uninstall", "%s/uninstall", "%s /Uninstall", "%s /uninstall /silent", "%s /uninstall  x",
    "%s /removeonedrive", "%s /removeonedrive /uninstall", "%s /uninstall/removeonedrive",
    "%s /uninstall /RemoveOneDrive",
    "%s /uninstall\t/removeonedrive", "%s /uninstall /removeonedrive /silent", "%s /uninstall /removeonedrive\n",
    "%s /uninstall /removeonedrive /removeonedrive", "%s /uninstall /removeonedrives", "%s /uninstall removeonedrive",
    '"%s /uninstall', '%s" /uninstall', '"%s /uninstall"', "%s\t/uninstall", "%s /uninstall\t",
    "%s /allusers /uninstall", "cmd.exe /c %s /uninstall", r"C:\Windows\SysWOW64\OneDriveSetup.exe /uninstall",
    r"LOCAL\OneDriveSetup.exe /uninstall", r"LOCAL\24.1\x\OneDriveSetup.exe /uninstall",
    r"LOCAL\24.1\..\OneDriveSetup.exe /uninstall", r"LOCAL\..\OneDriveSetup.exe /uninstall",
    r"LOCAL\24.1\Other.exe /uninstall", "%s /uninstall\n", "%s /uninstall \n"])
def test_another_uninstall_command_is_never_run(pc, command):
    pc.install(command.replace("LOCAL", str(pc.local)))
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "uninstall command is not the expected one")


def test_an_uninstall_command_with_a_variable_is_never_run(pc):
    pc.install(kind=winreg.REG_EXPAND_SZ)
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "uninstall command is not the expected one")


def test_a_missing_uninstaller_stops_it(pc):
    pc.install()
    pc.setup.unlink()
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "its uninstaller is not there")


@pytest.mark.parametrize("gone", ["key", "value"])
def test_a_missing_uninstall_entry_is_not_an_unexpected_command(pc, gone):
    pc.install()
    entry = q(pc.root + chr(92) + ENTRY)
    powershell(f"Remove-Item {entry} -Recurse" if gone == "key" else f"Remove-ItemProperty {entry} UninstallString")
    code, out = pc.run()
    assert code == 1 and "not the expected one" not in out, out
    # It names the case, what is left, and where the steps by hand are
    _refused(pc, out, "its uninstall command is missing", "OneDrive.exe, the autostart", "step 6e (b)")


@pytest.mark.parametrize("user", [True, False])
@pytest.mark.parametrize("key", ["HKLM\\SOFTWARE\\" + UNINSTALL, "HKLM\\SOFTWARE\\WOW6432Node\\" + UNINSTALL])
def test_an_installation_for_all_users_is_refused(pc, key, user):
    if user:
        pc.install()
    pc.set(key, {"UninstallString": ("x", winreg.REG_SZ)})
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "for all users")


@pytest.mark.parametrize(("breaks", "says"), [
    ("$global:SignStatus = 'NotSigned'", "NotSigned"), ("$global:SignStatus = 'HashMismatch'", "HashMismatch"),
    ("$global:SignStatus = 'UnknownError'", "UnknownError"), ("$global:Signer = 'Example Ltd'", "somebody else"),
    ("$global:Signer = 'Microsoft Corporation Ltd'", "somebody else"), ("$global:Signer = $null", "somebody else"),
    ("function Get-AuthenticodeSignature { throw 'cannot check' }", "cannot check"),
    ("function Get-AuthenticodeSignature { }", "signature")])
def test_an_uninstaller_without_a_valid_microsoft_signature_is_never_run(pc, breaks, says):
    pc.install()
    code, out = pc.run(breaks + "\n")
    assert code == 1 and pc.setup.exists()
    _refused(pc, out, says)


def test_a_running_uninstaller_stops_it(pc):
    pc.install()
    code, out = pc.run("$global:Procs = @(New-FakeProcess 'OneDriveSetup.exe' 'S-1-5-21-1')\n")
    assert code == 1
    _refused(pc, out, "OneDriveSetup.exe is running")


@pytest.mark.parametrize(("mode", "text"), [("", ""), ("cleanup", ""), ("onedrive", "x")])
def test_a_wrong_choice_changes_nothing(pc, mode, text):
    pc.install()
    code, out = pc.run(mode=mode, text=text)
    assert code == 1 and "no setting was changed" in out and "START" not in out and not list(pc.data.iterdir()), out


def test_nothing_is_started_when_the_snapshot_cannot_be_saved(pc):
    pc.install()
    (pc.data / SNAPSHOTS).mkdir()  # not protected
    code, out = pc.run()
    assert code == 1
    _refused(pc, out, "cannot be used")


# --- the time -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("breaks", [
    "$global:Clock = 61\n",  # already late when it starts to count
    # Late only after the snapshot was saved: the new snapshot is removed again
    "function ConvertTo-Json { param($InputObject, $Depth) $global:Clock = 61\n"
    "Microsoft.PowerShell.Utility\\ConvertTo-Json -InputObject $InputObject -Depth $Depth }\n"])
def test_a_late_run_is_not_tried_and_is_no_folder_problem(pc, breaks):
    pc.install()
    pc.files("a")
    code, out = pc.run(breaks)
    assert code == 1 and "folders" not in out
    _refused(pc, out, "not tried", "run it again")


def test_the_uninstaller_gets_only_the_time_that_is_left(pc):
    pc.install()
    code, out = pc.run("$global:Ends = $false\n$global:Clock = 40\n")
    assert code == 1 and "WAIT 80000" in out and "ended with exit code" not in out, out  # until second 120
    assert "still running" in out and "still there: the uninstall entry" in out


def test_the_wait_is_never_longer_than_its_limit(pc):
    pc.install()
    code, out = pc.run("$global:Ends = $false\n$global:Clock = -500\n")
    assert code == 1 and "WAIT 120000" in out, out


def test_a_clock_that_is_before_the_start_of_powershell_stops_it(pc):
    pc.install()
    code, out = pc.run("function Get-Date { param($Format) if ($Format) { 'now' } else { [datetime]'2000-01-01' } }\n")
    assert code == 1
    _refused(pc, out, "not tried", "the clock changed")


def test_a_clock_that_jumps_during_the_run_changes_nothing():
    """Real: for the script, a start that is now in the future is the same as a clock that jumped back."""
    jump = "$times[0] = $times[0].AddHours(1)\nStart-Sleep 3\n"
    result = run_child(powershell_argv(PREFIX + "\n" + jump + "[int](Get-Age)"), 120)
    assert result.returncode == 0 and 3 <= int(result.stdout.split()[-1]) < 100, result


def test_the_limits_leave_room_before_180_seconds():
    limits = {name: int(value) for name, value in re.findall(r"^\$(latest\w+) = (\d+)", SCRIPT, re.M)}
    assert list(limits) == ["latestStart", "latestEnd", "latestCount"]
    assert limits["latestStart"] <= 60 and limits["latestEnd"] <= 120 and limits["latestCount"] <= 150


def test_the_age_counts_from_the_start_of_powershell():
    """Real: 3 seconds before the script's first line are counted too."""
    result = run_child(powershell_argv("Start-Sleep 3\n" + PREFIX + "\n[int](Get-Age)"), 120)
    assert result.returncode == 0 and 3 <= int(result.stdout.split()[-1]) < 100, result


def test_a_start_that_fails_is_read_back_and_kept_open(pc):
    pc.install()
    code, out = pc.run("function Start-Process { throw 'cannot start' }\n")
    assert code == 1 and "cannot start" in out and "still there" in out and "no setting was changed" not in out, out
    assert len(pc.saved("*.json")) == 1 and pc.saved("*.done") == []


def test_an_exit_code_that_cannot_be_read_is_unknown(pc):
    pc.install()
    code, out = pc.run("$global:Returned = $null\n")
    assert code == 0 and "ended with exit code unknown" in out, out


# --- a later run ----------------------------------------------------------------------------------------


CHANGED = "FAILED OneDrive folders: its folders are not as in the first snapshot"


def _lose(pc) -> str:
    return f"function Drop-Process {{ [IO.File]::Delete({q(pc.folder / 'a')}); $global:Procs = @() }}\n"


def test_a_changed_folder_stays_a_failure_in_every_later_run(pc):
    pc.install()
    pc.files("a", "b")
    code, out = pc.run(_lose(pc))
    assert code == 1 and CHANGED in out and out.strip().splitlines()[-1] == "RESULT: FAILED (1): OneDrive folders", out
    [snapshot] = pc.saved("onedrive-*.json")
    code, out = pc.run()  # OneDrive is gone now, but the folder is still different
    assert code == 1 and CHANGED in out and "it was not installed" not in out and "RESULT: OK" not in out, out
    pc.files("c")  # the same number again: a difference that was seen once is never cleared
    code, out = pc.run()
    assert code == 1 and CHANGED in out, out
    assert pc.saved("onedrive-*.json") == [snapshot] and pc.saved("*.done") == []


def _ends_by_itself(pc) -> None:
    powershell(f"$ErrorActionPreference='Stop'; Remove-Item {q(pc.root + chr(92) + ENTRY)} -Recurse\n"
               f"Remove-ItemProperty {q(pc.root + chr(92) + RUN)} OneDrive; Remove-Item {q(pc.local)} -Recurse")


@pytest.mark.parametrize("installed", [True, False])
@pytest.mark.parametrize("user", ["S-1-5-21-1", "", None, 5])
def test_a_first_snapshot_of_another_or_no_user_stops_the_run_and_is_never_done(pc, user, installed):
    pc.install()
    pc.files("a")
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    del data["user"]
    snapshot.write_text(json.dumps(data if user is None else {**data, "user": user}), encoding="utf-8")
    before = snapshot.read_bytes()
    if not installed:
        _ends_by_itself(pc)
    code, out = pc.run()
    assert code == 1 and "START" not in out and "RESULT: OK" not in out and "from this user" in out, out
    assert "no setting was changed" in out and "S-1-5-21" not in out
    assert pc.saved("onedrive-*") == [snapshot] and snapshot.read_bytes() == before


def test_a_new_onedrive_folder_stops_a_second_try(pc):
    pc.install()
    pc.files("a")
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    (pc.profile / "OneDrive - New").mkdir()
    code, out = pc.run()
    assert code == 1 and "START" not in out and "is not in the first snapshot" in out, out
    assert pc.profile.name not in out and pc.saved("onedrive-*") == [snapshot]


@pytest.mark.parametrize("installed", [True, False])
def test_more_than_one_first_snapshot_stops_the_run(pc, installed):
    pc.install()
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    other = snapshot.with_name("onedrive-20000101-000000-abcdef.json")
    other.write_bytes(snapshot.read_bytes())
    if not installed:
        _ends_by_itself(pc)
    code, out = pc.run()
    assert code == 1 and "START" not in out and "more than one first snapshot" in out, out
    assert pc.saved("onedrive-*") == [other, snapshot]


@pytest.mark.parametrize("installed", [True, False])
@pytest.mark.parametrize("first", ["another user's", "ours", "unreadable"])
def test_the_owner_of_every_first_snapshot_is_checked(pc, first, installed):
    pc.install()
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [ours] = pc.saved("onedrive-*.json")
    data = json.loads(ours.read_text(encoding="utf-8"))
    theirs = ours.with_name("onedrive-29990101-000000-abcdef.json")
    if first == "another user's":
        theirs = theirs.with_name("onedrive-20000101-000000-abcdef.json")
    theirs.write_text(json.dumps({**data, "user": "S-1-5-21-1"}), encoding="utf-8")
    if first == "unreadable":
        ours.write_text("{")
    before = {path: path.read_bytes() for path in pc.saved("onedrive-*")}
    if not installed:
        _ends_by_itself(pc)
    code, out = pc.run()
    # Only the other user's file is named: "more than one" would send the owner to the wrong case
    assert code == 1 and "START" not in out and f"from this user ({theirs.name})" in out, out
    assert "more than one" not in out and "S-1-5-21" not in out and "RESULT: OK" not in out, out
    assert {path: path.read_bytes() for path in pc.saved("onedrive-*")} == before


def test_another_user_s_finished_snapshot_does_not_count(pc):
    pc.install()
    assert pc.run()[0] == 0
    [snapshot] = pc.saved("onedrive-*.json")
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    snapshot.write_text(json.dumps({**data, "user": "S-1-5-21-1"}), encoding="utf-8")
    code, out = pc.run()
    assert code == 0 and "it was not installed" in out, out


@pytest.mark.parametrize("lost", [False, True])
def test_a_run_after_one_that_ran_out_of_time_compares_with_the_first_snapshot(pc, lost):
    pc.install()
    pc.files("a", "b")
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    before = snapshot.read_bytes()
    _ends_by_itself(pc)
    if lost:
        (pc.folder / "a").unlink()
    code, out = pc.run()
    assert snapshot.read_bytes() == before and pc.saved("onedrive-*.json") == [snapshot]
    if lost:
        assert code == 1 and CHANGED in out and pc.saved("*.done") == [], out
    else:
        assert code == 0 and "removed OneDrive" in out and len(pc.saved("*.done")) == 1 and "START" not in out, out


def test_a_second_try_keeps_the_first_snapshot_and_stops_when_a_folder_changed(pc):
    pc.install()
    pc.files("a", "b")
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    assert pc.run("$global:Ends = $false\n")[0] == 1
    assert pc.saved("onedrive-*.json") == [snapshot]
    (pc.folder / "a").unlink()
    code, out = pc.run()
    assert code == 1 and "START" not in out and "not as in the first snapshot" in out, out
    assert pc.saved("onedrive-*.json") == [snapshot] and len(pc.saved("*.changed")) == 1
    pc.files("a")
    code, out = pc.run()
    assert code == 1 and "START" not in out and "not as in the first snapshot" in out, out


def test_a_folder_that_could_not_be_counted_again_can_be_checked_later(pc):
    pc.install()
    pc.files("a")
    code, out = pc.run("function Drop-Process { $global:Clock = 151 }\n")
    assert code == 1 and "FAILED OneDrive folders: could not be read back" in out and pc.saved("*.changed") == [], out
    code, out = pc.run()
    assert code == 0 and "removed OneDrive" in out and len(pc.saved("*.done")) == 1, out


@pytest.mark.parametrize("damage", [
    "", "{", "[]", "{}", '{"format": 1}', '{"format": 2, "folders": []}', '{"format": 1, "folders": null}',
    '{"format": 1, "folders": [{"path": "C:\\\\x"}]}', '{"format": 1, "folders": [{"entries": 1}]}',
    '{"format": 1, "folders": [{"path": "C:\\\\x", "entries": "1"}]}'])
def test_a_first_snapshot_that_cannot_be_used_keeps_the_step_open(pc, damage):
    pc.install()
    assert pc.run("$global:Ends = $false\n")[0] == 1
    [snapshot] = pc.saved("onedrive-*.json")
    snapshot.write_text(damage)
    powershell(f"Remove-Item {q(pc.root + chr(92) + ENTRY)} -Recurse")
    code, out = pc.run()
    assert code == 1 and "START" not in out and "RESULT: OK" not in out and "first snapshot" in out, out
    assert snapshot.read_text() == damage and pc.saved("*.done") == []


def test_after_an_ok_the_folders_are_not_compared_any_more(pc):
    pc.install()
    pc.files("a")
    assert pc.run()[0] == 0
    (pc.folder / "a").unlink()
    code, out = pc.run()
    assert code == 0 and "it was not installed" in out, out


def test_a_run_without_its_end_mark_is_no_ok(pc):
    pc.install()
    code, out = pc.run(helpers="$save = ${function:Save-ProtectedFile}\nfunction Save-ProtectedFile($Path, $Bytes, "
                               "$UsersRead) { if ($Path -like '*.done') { throw 'disk full' }\n"
                               "& $save $Path $Bytes $UsersRead }\n")
    assert code == 1 and "FAILED end mark" in out and "disk full" in out and "RESULT: OK" not in out, out


MARKER = "PRIVATE-MARKER"
PRIVATE = f"throw (New-Object IO.IOException {q(MARKER)})"


@pytest.mark.parametrize(("breaks", "helpers"), [
    (f"function Get-AuthenticodeSignature {{ {PRIVATE} }}\n", ""),  # before the start
    (f"function Start-Process {{ {PRIVATE} }}\n", ""),
    (f"function Drop-Process {{ {PRIVATE} }}\n", ""),  # while it is waited for
    ("function Drop-Process { $global:Later = $true }\n"
     f"function Get-CimInstance {{ if ($global:Later) {{ {PRIVATE} }} }}\n", ""),
    ("function Drop-Process { $global:Later = $true }\n",
     "$realCount = ${function:Get-EntryCount}\nfunction Get-EntryCount($Path, $Limit) {\n"
     f"if ($global:Later) {{ {PRIVATE} }}\n& $realCount $Path $Limit }}\n"),
    ("", f"$save = ${{function:Save-ProtectedFile}}\nfunction Save-ProtectedFile($Path, $Bytes, $UsersRead) {{\n"
         f"if ($Path -like '*.done') {{ {PRIVATE} }}\n& $save $Path $Bytes $UsersRead }}\n")])
def test_the_text_of_an_unexpected_error_is_never_printed(pc, breaks, helpers):
    pc.install()
    pc.files("a")
    code, out = pc.run(breaks, helpers)
    assert code == 1 and "RESULT: OK" not in out and pc.saved("*.done") == [], out
    assert MARKER not in out and pc.profile.name not in "".join(
        line for line in out.splitlines() if not line.startswith("START ")), out
    # A case that the script does not cover: what to do is part of the line
    # PowerShell wraps what is thrown inside a method call (the fake WaitForExit) in its own type
    assert re.search(r"an unexpected error \((IOException|MethodInvocationException)\): "
                     r"not covered here, so remove nothing by hand and tell the owner", out), out


# --- real parts -----------------------------------------------------------------------------------------


PREFIX = SCRIPT[:SCRIPT.index(HELPERS_END)]
# No window input, no child, and it ends by itself
LONG = "/d /c for /L %i in (1,1,100000000) do @rem"


def _ours(path: Path) -> list[psutil.Process]:
    found = []
    for process in psutil.process_iter():
        try:
            if os.path.normcase(process.exe()) == os.path.normcase(str(path)):
                found.append(process)
        except (psutil.Error, OSError):
            continue
    return found


@pytest.fixture
def program(tmp_path):
    """A copy of cmd.exe with a name of its own. Every process of it is ended, also after a failure."""
    path = tmp_path / f"remoteos test {secrets.token_hex(6)}.exe"
    path.write_bytes((Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe").read_bytes())
    try:
        yield path
    finally:
        for process in _ours(path):
            try:
                process.kill()
                process.wait(20)
            except psutil.NoSuchProcess:
                continue  # it ended by itself
        assert _ours(path) == []


def _start_script(program: Path, arguments: str, end: int) -> str:
    """The script's own start and wait, with another program."""
    text = PREFIX
    for old, new in {"$latestEnd = 120": f"$latestEnd = {end}",
                     "@(Get-OneDriveLeft).Count": "0",  # never the runner's OneDrive
                     "$null = $process.Handle": "$null = $process.Handle; "
                     f"[IO.File]::WriteAllText({q(str(program) + '.pid')}, \"$($process.Id)\")"}.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text + f"""
$lock = [IO.File]::Open({q(program)}, 'Open', 'Read', 'Read')
try {{ [IO.File]::WriteAllText({q(program)}, 'x'); 'CHANGED' }} catch {{ 'LOCKED' }}
Invoke-Apply 'OneDrive' {{ Invoke-Uninstaller {q(program)} {q(arguments)} }}
"exit code <$exitCode>"
Write-Result 'OneDrive' {{ }}
Exit-WithResult
"""


def _started(program: Path) -> int:
    return int(Path(str(program) + ".pid").read_text())


def test_a_locked_program_starts_and_its_exit_code_is_read(program):
    result = run_child(powershell_argv(_start_script(program, "/d /c exit -2147219813", 100)), 120)
    assert result.returncode == 0 and "LOCKED" in result.stdout and "CHANGED" not in result.stdout, result
    assert "exit code <-2147219813>" in result.stdout
    program.unlink()  # the lock is gone


def test_a_normal_end_of_the_script_leaves_the_program_running_and_the_reply_comes_back(program):
    begun = time.monotonic()
    result = run_child(powershell_argv(_start_script(program, LONG, 5)), 90)
    assert time.monotonic() - begun < 60  # the program does not hold the reply's pipes
    assert result.returncode == 1 and "still running" in result.stdout, result
    [left] = _ours(program)
    assert left.pid == _started(program) and left.username() == psutil.Process().username()


def test_a_call_that_times_out_also_ends_the_program(program):
    """What the skill says: the uninstaller can be ended partway."""
    with pytest.raises(subprocess.TimeoutExpired):
        run_child(powershell_argv(_start_script(program, LONG, 120)), 30)
    started = _started(program)  # it really had started
    deadline = time.monotonic() + 20
    while _ours(program) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert started and _ours(program) == []


def test_the_owner_of_a_real_process_is_read(program):
    start, end = "function Get-OneDriveProcesses", "function Get-OneDriveLeft"
    assert SCRIPT.count(start) == SCRIPT.count(end) == 1
    helper = SCRIPT[SCRIPT.index(start):SCRIPT.index(end)]
    helper = helper.replace("OneDriveSetup.exe", "no-such-program.exe").replace("OneDrive.exe", program.name)
    [me] = re.findall(r"^\$me = .*$", SCRIPT, re.M)
    call = "$ErrorActionPreference='Stop'\n" + me + "\n" + helper + "\n\"<$(@(Get-OneDriveProcesses) -join ',')>\""
    assert powershell(call) == "<>"
    process = subprocess.Popen(f'"{program}" {LONG}', stdin=subprocess.DEVNULL)
    try:
        assert powershell(call) == "<the process>"
    finally:
        process.kill()
        process.wait(20)


def test_the_real_signature_check_on_a_locked_file():
    """Read only, on Edge (Microsoft) and this Python (not Microsoft, signed or not). The check starts neither."""
    start, end = "function Get-SignatureProblem", "function Get-FirstSnapshot"
    assert SCRIPT.count(start) == SCRIPT.count(end) == 1
    edge = powershell("Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) "
                      "'Microsoft\\Edge\\Application\\msedge.exe'")
    out = powershell("$ErrorActionPreference='Stop'\n" + SCRIPT[SCRIPT.index(start):SCRIPT.index(end)] + f"""
foreach ($file in {q(edge)}, {q(Path(sys.base_prefix) / 'python.exe')}) {{
    $held = [IO.File]::Open($file, 'Open', 'Read', 'Read')
    try {{ "<$(Get-SignatureProblem $file)>" }} finally {{ $held.Dispose() }}
}}""")
    good, other = out.splitlines()
    assert good == "<>" and ("somebody else" in other or "signature of its uninstaller is" in other), out


def test_the_script_is_ascii():
    assert SCRIPT.isascii()
