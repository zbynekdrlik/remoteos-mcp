"""The shop PC skill's optimize.ps1 (#141) in Windows PowerShell 5.1: a full snapshot before the first
change, every line printed after the read-back, exit 1 on any failure.

The registry is real but below a key of the test's own; services, tasks, powercfg, explorer and the
native class are fakes. The real native class is tested apart (it reads the power plan; the one
animation it changes is put back).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import winreg
from datetime import datetime

import pytest
from shop_pc_harness import (
    SKILL,
    native_class,
    powershell,
    q,
    read_values,
    redirect,
    settings_script,
    write_values,
)

from remoteos.platform.command import powershell_argv

SCRIPT = settings_script("optimize.ps1", "optimize")
POLICIES = r"HKLM\SOFTWARE\Policies"
SITE_KEYS = [POLICIES + r"\Google\Chrome\NotificationsAllowedForUrls",
             POLICIES + r"\Microsoft\Edge\NotificationsAllowedForUrls"]
SITE, OTHER = "https://app.example.test:443", "https://other.example.test:8443"

FAKES = r"""
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic;
public static class ShopPcSystem {
  public static string Scheme = "381b4222-f694-41f0-9685-ff5bb260df2e";
  public static Dictionary<string,long> Power = new Dictionary<string,long>();
  public static HashSet<int> Off = new HashSet<int>();
  public static bool SetIgnored = false;
  public static string ActiveScheme() { return Scheme; }
  public static long PowerValue(string scheme, string sub, string setting, bool ac) {
    long v; return Power.TryGetValue(setting + ac, out v) ? v : 1800; }
  public static bool Animation(int get) { return !Off.Contains(get); }
  public static void AnimationOff(int get) { if (!SetIgnored) Off.Add(get); }
}
'@
$global:Calls = New-Object System.Collections.ArrayList
$global:Services = @{}
foreach ($n in 'WSearch','SysMain','DiagTrack') {
    $global:Services[$n] = [pscustomobject]@{ Name = $n; Status = 'Running'; StartType = 'Automatic' } }
# Task Scheduler's COM objects: 3 = ready, 1 = disabled
function Get-TaskParent($Path) {
    $end = $Path.LastIndexOf('\')
    if ($end -gt 0) { $Path.Substring(0, $end) } else { '\' }
}
function New-FakeTask($Path, $Hidden) {
    $task = [pscustomobject]@{ Name = $Path.Substring($Path.LastIndexOf('\') + 1); Path = $Path; On = $true
        Hidden = [bool]$Hidden; Leftover = $false }
    $task | Add-Member ScriptProperty Enabled { $this.On } { Set-FakeEnabled $this $args[0] }
    $task | Add-Member ScriptProperty State { if ($this.On) { 3 } else { 1 } } -PassThru
}
function Set-FakeEnabled($Task, $Value) { $Task.On = $Value }
function New-FakeList($Where, $Items) {
    $all = @($Items | Where-Object { $_ })
    $list = [pscustomobject]@{ Items = $all; Count = $all.Count }
    if ($global:TaskError -eq "Count $Where") { $list.Count = $null }
    if ($global:TaskError -eq "Item $Where") { $list.Items = @($null) * $all.Count }
    $list | Add-Member NoteProperty Broken ($global:TaskError -eq "Item throws $Where")
    $list | Add-Member ScriptMethod Item { param($n)
        if ($this.Broken) { throw 'item cannot be read' }
        $this.Items[$n - 1] } -PassThru  # from 1, as in COM
}
function New-FakeFolder($Path) {
    $folder = [pscustomobject]@{ Path = $Path }
    $folder | Add-Member ScriptMethod GetTasks { param($flags) $here = $this.Path
        if ($global:TaskError -eq "GetTasks $here") { throw 'tasks cannot be read' }
        New-FakeList "tasks $here" @($global:Tasks | Where-Object {
            (Get-TaskParent $_.Path) -eq $here -and ($flags -eq 1 -or -not $_.Hidden) }) }
    $folder | Add-Member ScriptMethod GetFolders { param($flags) $here = $this.Path
        if ($global:TaskError -eq "GetFolders $here") { throw 'folders cannot be read' }
        New-FakeList "folders $here" @($global:TaskFolders | Where-Object { (Get-TaskParent $_) -eq $here } |
            ForEach-Object { New-FakeFolder $_ }) }
    $folder | Add-Member ScriptMethod GetTask { param($path)
        $found = @($global:Tasks | Where-Object { $_.Path -eq $path })
        if (-not $found.Count -or $found[0].Leftover) { throw 'no such task' }
        $found[0] } -PassThru
}
$global:TaskError = ''
$global:TaskFolders = '\Vendor', '\Vendor\Deep'
$global:Tasks = @((New-FakeTask '\OneDrive Reporting'), (New-FakeTask '\Vendor\Deep\My OneDrive'))
$global:Explorer = $true
function Get-Service { param($Name) $global:Services.Values | Where-Object { $_.Name -like $Name } }
function Set-Service { param($Name, $StartupType)
    [void]$global:Calls.Add("Set-Service"); $global:Services[$Name].StartType = $StartupType }
function Stop-Service { param($Name, [switch]$Force) $global:Services[$Name].Status = 'Stopped' }
# As on a PC with broken task entries, in every test (#148)
function Get-ScheduledTask { throw 'The system cannot find the file specified.' }
function Disable-ScheduledTask { throw 'The system cannot find the file specified.' }
function Get-Process { param($Name) if ($global:Explorer) { [pscustomobject]@{ Name = 'explorer' } } }
function Stop-Process { param($Name, [switch]$Force) $global:Explorer = $false }
function Start-Process { param($FilePath) $global:Explorer = $true }
function Start-Sleep { }
function Get-CimInstance { throw 'no counters here' }
$global:PowercfgFails = ''
function powercfg {
    $line = $args -join ' '; [void]$global:Calls.Add("powercfg $line"); $global:LASTEXITCODE = 0
    if ($global:PowercfgFails -and $line -like $global:PowercfgFails) { $global:LASTEXITCODE = 1; return }
    $standby = '29f6c1db-86da-48c5-9fdb-f2b67b1f44da'; $hibernate = '9d7815a6-7ee4-497e-8888-515a05f02364'
    $monitor = '3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e'
    switch -Wildcard ($line) {
        '/setactive *' { [ShopPcSystem]::Scheme = $args[1] }
        '/change standby-timeout-ac 0' { [ShopPcSystem]::Power[$standby + 'True'] = 0 }
        '/change standby-timeout-dc 0' { [ShopPcSystem]::Power[$standby + 'False'] = 0 }
        '/change hibernate-timeout-ac 0' { [ShopPcSystem]::Power[$hibernate + 'True'] = 0 }
        '/change hibernate-timeout-dc 0' { [ShopPcSystem]::Power[$hibernate + 'False'] = 0 }
        '/change monitor-timeout-ac 0' { [ShopPcSystem]::Power[$monitor + 'True'] = 0 }
        '/change monitor-timeout-dc 0' { [ShopPcSystem]::Power[$monitor + 'False'] = 0 }
        '/hibernate off' { Set-ItemProperty 'ROOT\HKLM\SYSTEM\CurrentControlSet\Control\Power' HibernateEnabled 0 }
    }
}
"""


# The script's own helpers come after the fakes, so a test's version of one goes in here
HELPERS_END = "# --- 1. The snapshot"
# Windows 10, whatever the runner has
CONNECT = r"function Get-TaskRoot { New-FakeFolder '\' }" + "\nfunction Get-WindowsBuild { 19045 }\n"


class Pc:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data = tmp_path / "ProgramData"
        self.data.mkdir()
        power = q(self.root + r"\HKLM\SYSTEM\CurrentControlSet\Control\Power")
        run = q(self.root + r"\HKCU\Software\Microsoft\Windows\CurrentVersion\Run")
        powershell(f"""$ErrorActionPreference='Stop'
New-Item {power} -Force | Out-Null
New-ItemProperty {power} HibernateEnabled -Value 1 -PropertyType DWord | Out-Null
$run = {run}
New-Item $run -Force | Out-Null
New-ItemProperty $run OneDrive -Value '%LOCALAPPDATA%\\x.exe' -PropertyType ExpandString | Out-Null
New-ItemProperty $run MicrosoftEdgeAutoLaunch_1 -Value 'edge' -PropertyType String | Out-Null
New-ItemProperty $run KeepMe -Value 'keep' -PropertyType String | Out-Null""")

    def run(self, breaks: str = "", data: str | None = None, as_text: bool = False,
            sites: str = "", helpers: str = "") -> tuple[int, str]:
        script = redirect(settings_script("optimize.ps1", "optimize", sites), self.root)
        script = script.replace(r"C:\hiberfil.sys", str(self.tmp / "hiberfil.sys"))
        assert script.count(HELPERS_END) == 1
        script = script.replace(HELPERS_END, CONNECT + helpers + HELPERS_END)
        fakes = FAKES.replace("ROOT", self.root) + breaks + "\n"
        path = self.tmp / "run.ps1"
        path.write_text(fakes + script, encoding="utf-8-sig")
        if as_text:  # only the real text counts for the command line's limit
            (self.tmp / "fakes.ps1").write_text(fakes, encoding="utf-8")
            script = f". ([ScriptBlock]::Create([IO.File]::ReadAllText({q(self.tmp / 'fakes.ps1')})))\n" + script
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
        result = subprocess.run(
            powershell_argv(script) if as_text else argv, capture_output=True,
            text=True, encoding="oem", timeout=180, stdin=subprocess.DEVNULL,
            env={**os.environ, "ProgramData": data or str(self.data)})
        return result.returncode, result.stdout + result.stderr

    def snapshot(self) -> dict:
        [path] = self.data.rglob("*.json")
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def run_names(self) -> list[str]:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            self.key + r"\HKCU\Software\Microsoft\Windows\CurrentVersion\Run") as key:
            return [winreg.EnumValue(key, i)[0] for i in range(winreg.QueryInfoKey(key)[1])]

    def get(self, path: str, *names: str) -> dict:
        return read_values(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}", names)

    def set(self, path: str, values: dict) -> None:
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}"))
        write_values(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}", values)

    def policy_exists(self) -> bool:
        path = q(self.root + r"\HKLM\SOFTWARE\Policies")
        return powershell(f"Test-Path {path}") == "True"


@pytest.fixture
def pc(tmp_path):
    case = Pc(tmp_path)
    try:
        yield case
    finally:
        powershell(f"$ErrorActionPreference='Stop'; Remove-Item {q(case.root)} -Recurse")


def test_all_is_set_read_back_and_summarised(pc):
    code, out = pc.run()
    assert code == 0, out
    assert "FAILED" not in out and re.search(r"RESULT: OK, \d+ settings read back", out)
    assert pc.run_names() == ["KeepMe"]
    assert out.count("removed autostart") == 2


@pytest.mark.parametrize(("breaks", "code", "last"), [
    ("", 0, "RESULT: OK,"), ("function Start-Process { }\n", 1, "RESULT: FAILED (1): explorer")])
def test_it_works_as_the_text_of_a_shell_call(pc, breaks, code, last):
    got, out = pc.run(breaks, as_text=True)  # the Shell tool's own argv, as the skill sends it
    assert got == code and out.strip().splitlines()[-1].startswith(last), out


@pytest.mark.parametrize(("build", "used"), [(19045, True), (22000, False), (26100, False)])
def test_the_news_policy_is_only_for_windows_10(pc, build, used):
    # Windows 11 refuses the write, also for an administrator (seen on a shop PC, #190)
    refuse = "" if used else ("function New-ItemProperty { param($Name)\n"
                              "if ($Name -eq 'EnableFeeds') { throw 'denied' }\n"
                              "Microsoft.PowerShell.Management\\New-ItemProperty @args -Name $Name }\n")
    code, out = pc.run(refuse, helpers=f"function Get-WindowsBuild {{ {build} }}\n")
    assert code == 0 and "FAILED" not in out, out
    assert ("EnableFeeds" in out) is used, out
    assert ("EnableFeeds" in [entry["name"] for entry in pc.snapshot()["registry"]]) is used
    assert "DisableWindowsConsumerFeatures" in out and "HideSCAMeetNow" in out


def test_the_real_build_is_the_one_in_the_registry():
    [helper] = re.findall(r"^function Get-WindowsBuild .*$", SCRIPT, re.M)
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
        assert powershell(f"{helper}\nGet-WindowsBuild") == winreg.QueryValueEx(key, "CurrentBuildNumber")[0]


def test_the_snapshot_holds_the_old_values_and_the_absent_ones(pc):
    assert pc.run()[0] == 0
    snapshot = pc.snapshot()
    registry = {entry["name"]: entry for entry in snapshot["registry"]}
    assert registry["HibernateEnabled"]["value"] == 1 and registry["HibernateEnabled"]["kind"] == "DWord"
    assert registry["StartupBoostEnabled"]["exists"] is False
    assert registry["TaskbarAnimations"]["exists"] is False
    run = {entry["name"]: entry for entry in snapshot["autostart"]}
    assert run["OneDrive"]["kind"] == "ExpandString" and run["OneDrive"]["value"].startswith("%LOCALAPPDATA%")
    assert set(run) == {"OneDrive", "MicrosoftEdgeAutoLaunch_1"}
    services = {entry["name"]: entry for entry in snapshot["services"]}
    assert services["WSearch"]["startType"] == "Automatic" and services["WSearch"]["status"] == "Running"
    assert snapshot["tasks"] == [
        {"name": "OneDrive Reporting", "path": "\\OneDrive Reporting", "enabled": True, "state": 3}]
    assert snapshot["activeScheme"] == "381b4222-f694-41f0-9685-ff5bb260df2e"
    assert len(snapshot["power"]) == 12 and all(entry["seconds"] == 1800 for entry in snapshot["power"])
    assert [entry["setting"] for entry in snapshot["power"]].count("monitor") == 4
    assert 0x0010 in [entry["action"] for entry in snapshot["animations"]]  # the screensaver
    for name in ("ScreenSaveActive", "DefaultNotificationsSetting", "PasswordManagerEnabled",
                 "ScoobeSystemSettingEnabled", "CreateDesktopShortcutDefault", "SubscribedContent-353696Enabled"):
        assert registry[name]["exists"] is False
    assert snapshot["allowedSites"] == [] and snapshot["blockedSites"] == []
    assert 0x1014 in [entry["action"] for entry in snapshot["animations"]]  # the selection fade
    assert snapshot["animations"] and all(entry["on"] for entry in snapshot["animations"])
    assert snapshot["hiberfil"] is False
    # The process, the script, the compiled class, all values read, and the snapshot folder ready
    assert len(snapshot["times"]) == 5
    times = [datetime.strptime(one, "%m/%d/%Y %H:%M:%S") for one in snapshot["times"]]
    assert times == sorted(times) and (times[-1] - times[0]).total_seconds() < 180


def test_an_unprotected_snapshot_folder_stops_the_run_before_any_change(pc):
    folder = pc.data / "remoteos-shop-pc-snapshots"
    folder.mkdir()
    (folder / "optimize-old.json").write_text("forged")
    code, out = pc.run("function Set-Service { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and folder.name in out and "RAN" not in out, out
    assert [path.name for path in folder.iterdir()] == ["optimize-old.json"]
    assert "OneDrive" in pc.run_names() and not pc.policy_exists()


def test_the_snapshot_is_only_for_administrators_and_system(pc):
    assert pc.run()[0] == 0
    [path] = pc.data.rglob("*.json")
    assert path.parent == pc.data / "remoteos-shop-pc-snapshots"
    for one in (path.parent, path):
        sddl = powershell(f"(Get-Acl -LiteralPath {q(one)}).Sddl")
        assert sddl.startswith(("O:BA", "O:SY")) and "D:P" in sddl, sddl
        assert all(ace.rstrip(")").endswith((";;;BA", ";;;SY")) for ace in sddl.split("(")[1:]), sddl


def test_a_second_run_keeps_the_first_snapshot(pc):
    assert pc.run()[0] == 0
    [first] = pc.data.rglob("*.json")
    before = first.read_bytes()
    assert pc.run()[0] == 0
    assert first.read_bytes() == before and len(list(pc.data.rglob("*.json"))) == 2


NO_CONNECT = "function Get-TaskRoot { throw 'no connection' }\n"


CALL, GOT_NO = "MethodInvocationException: ", "RuntimeException: got no "  # the exception's type


@pytest.mark.parametrize(("breaks", "helpers", "where", "kind", "says"), [
    ("", "", "", "", ""),
    ("", NO_CONNECT, "connecting", "RuntimeException: ", "no connection"),
    (r"$global:TaskError = 'GetTasks \'", "", "\\", CALL, "tasks cannot be read"),
    (r"$global:TaskError = 'GetTasks \Vendor\Deep'", "", r"\Vendor\Deep", CALL, "tasks cannot be read"),
    (r"$global:TaskError = 'GetFolders \'", "", "\\", CALL, "folders cannot be read"),
    (r"$global:TaskError = 'GetFolders \Vendor\Deep'", "", r"\Vendor\Deep", CALL, "folders cannot be read"),
    (r"$global:TaskError = 'Item throws tasks \Vendor\Deep'", "", r"\Vendor\Deep", CALL, "item cannot be read"),
    (r"$global:TaskError = 'Item throws folders \Vendor'", "", r"\Vendor", CALL, "item cannot be read"),
    # PowerShell turns an error in a COM property into $null
    (r"$global:TaskError = 'Count tasks \Vendor\Deep'", "", r"\Vendor\Deep", GOT_NO, "no Count"),
    (r"$global:TaskError = 'Count folders \Vendor'", "", r"\Vendor", GOT_NO, "no Count"),
    (r"$global:TaskError = 'Item tasks \Vendor\Deep'", "", r"\Vendor\Deep", GOT_NO, "no item"),
    (r"$global:TaskError = 'Item folders \Vendor'", "", r"\Vendor", GOT_NO, "no item"),
    # Any task without a name may be a OneDrive task
    ("$global:Tasks[1].Name = $null", "", r"\Vendor\Deep", GOT_NO, "no Name"),
    ("$global:Tasks[0].Path = $null; function Get-TaskParent { '\\' }; $global:TaskFolders = @()", "", "\\", GOT_NO,
     "no Path"),
    ("$global:Tasks[0].On = $null", "", "\\", GOT_NO, "no Enabled"),
    ("$global:Tasks[0] | Add-Member ScriptProperty State { $null } -Force", "", "\\", GOT_NO, "no State"),
])
def test_nothing_changes_when_the_snapshot_fails(pc, breaks, helpers, where, kind, says):
    data = None
    if not says:
        blocked = pc.tmp / "a-file"
        blocked.write_text("x")
        data = str(blocked)
    calls = "\nfunction Set-Service { throw 'must not run' }\nfunction powercfg { [Console]::Out.WriteLine('RAN') }\n"
    code, out = pc.run(breaks + calls, data, helpers=helpers)
    assert code == 1 and "no setting was changed" in out and "RESULT: FAILED" in out, out
    if says:
        assert f"FAILED snapshot: the scheduled tasks could not be read ({where}): {kind}" in out and says in out, out
        assert not list(pc.data.rglob("*.json"))
    assert "RAN" not in out and "must not run" not in out
    assert "OneDrive" in pc.run_names() and not pc.policy_exists()


@pytest.mark.parametrize(("breaks", "says"), [
    ("$global:PowercfgFails = '/setactive*'\n", "power plan"),
    ("$global:PowercfgFails = '/change hibernate-timeout-dc*'\n", "hibernate-timeout-dc"),
    ("$global:PowercfgFails = '/change monitor-timeout-ac*'\n", "monitor-timeout-ac"),
    ("$global:PowercfgFails = '/change monitor-timeout-dc*'\n", "monitor-timeout-dc"),
    ("$global:PowercfgFails = '/hibernate off'\n", "hibernation"),
    ("function Set-Service { throw 'denied' }\n", "WSearch"),
    ("function Stop-Service { }\n", "SysMain"),
    ("function Set-FakeEnabled { }\n", "OneDrive Reporting"),
    ("function Set-FakeEnabled { throw 'denied' }\n", "OneDrive Reporting"),
    # Not enabled any more, but still running
    ("$global:Tasks[0] | Add-Member ScriptProperty State { 4 } -Force\n", "OneDrive Reporting"),
    ("function New-ItemProperty { throw 'denied' }\n", "EnableFeeds"),
    ("function New-ItemProperty { }\n", "VisualFXSetting"),
    ("[ShopPcSystem]::SetIgnored = $true\n", "animation"),
    ("[ShopPcSystem]::SetIgnored = $true\n", "screensaver"),
    ("function New-ItemProperty { }\n", "ScreenSaveActive"),
    ("function New-ItemProperty { }\n", "SubscribedContent-310093Enabled"),
    ("function New-ItemProperty { }\n", "DefaultNotificationsSetting"),
    ("function Start-Process { }\n", "explorer"),
])
def test_any_failure_is_listed_and_exits_1(pc, breaks, says):
    code, out = pc.run(breaks)
    failed = [line for line in out.splitlines() if line.startswith("FAILED")]
    assert code == 1 and any(says in line for line in failed), out
    assert out.splitlines()[-1].startswith(f"RESULT: FAILED ({len(failed)})"), out
    assert "RESULT: OK" not in out


def test_a_task_error_without_a_message_is_still_a_failure(pc):
    code, out = pc.run(helpers="function Disable-OneDriveTask { $global:Tasks[0].On = $false\n"
                               "throw (New-Object Exception '') }\n")
    assert code == 1 and "FAILED task \\OneDrive Reporting: Exception:" in out, out
    assert out.splitlines()[-1] == "RESULT: FAILED (1): task \\OneDrive Reporting"


# Prints which tasks are on at the end
TASKS_AT_THE_END = ("function Get-CimInstance { foreach ($t in $global:Tasks) "
                    "{ [Console]::Out.WriteLine(\"task at the end: $($t.Path) $($t.On)\") }; throw 'x' }\n")


def test_broken_task_entries_do_not_stop_the_run_and_every_folder_is_searched(pc):
    """Get-ScheduledTask and Disable-ScheduledTask fail here, as on a PC with broken task entries (#148)."""
    code, out = pc.run(r"""$global:Tasks = @(
    (New-FakeTask '\OneDrive A'), (New-FakeTask '\Vendor\Deep\OneDrive A' $true),
    (New-FakeTask '\Vendor\onedrive b'), (New-FakeTask '\Vendor\Deep\My OneDrive'), (New-FakeTask '\Other'))
$global:Tasks[2].On = $false
""" + TASKS_AT_THE_END)
    assert code == 0, out
    found = {"\\OneDrive A": True, r"\Vendor\Deep\OneDrive A": True, r"\Vendor\onedrive b": False}
    assert {task["path"]: task["enabled"] for task in pc.snapshot()["tasks"]} == found
    assert {task["path"]: task["state"] for task in pc.snapshot()["tasks"]} == {
        path: 3 if on else 1 for path, on in found.items()}
    for path in found:
        assert f"ok task {path}" in out.splitlines() and f"task at the end: {path} False" in out, out
    for path in (r"\Vendor\Deep\My OneDrive", r"\Other"):
        assert f"task at the end: {path} True" in out, out


def test_tasks_with_the_same_name_in_two_folders_have_their_own_results(pc):
    code, out = pc.run(r"""$global:Tasks = @((New-FakeTask '\OneDrive A'), (New-FakeTask '\Vendor\OneDrive A'))
function Set-FakeEnabled($Task, $Value) { if ($Task.Path -ne '\OneDrive A') { $Task.On = $Value } }
""")
    assert code == 1 and out.splitlines()[-1] == "RESULT: FAILED (1): task \\OneDrive A", out
    assert "FAILED task \\OneDrive A: enabled is True, state 3" in out and r"ok task \Vendor\OneDrive A" in out, out


def test_a_task_with_the_disabled_state_that_is_still_enabled_is_a_failure(pc):
    code, out = pc.run("$global:Tasks[0] | Add-Member ScriptProperty State { 1 } -Force\n"
                       "function Set-FakeEnabled { }\n")
    assert code == 1 and "FAILED task \\OneDrive Reporting: enabled is True, state 1" in out.splitlines(), out


def test_a_listed_task_that_cannot_be_opened_does_not_stop_the_run_unless_it_is_a_onedrive_task(pc):
    """Seen in the field: Name, Path, Enabled and State can be read, but GetTask finds no such task (#148)."""
    broken = ("$global:Tasks += New-FakeTask '\\{0}'; $global:Tasks[-1].Leftover = $true\n"
              "try {{ [void](New-FakeFolder '\\').GetTask('\\{0}') }}\n"
              "catch {{ [Console]::Out.WriteLine('CANNOT OPEN') }}\n")
    code, out = pc.run(broken.format("Leftover") + TASKS_AT_THE_END)
    assert code == 0 and "CANNOT OPEN" in out and "task at the end: \\Leftover True" in out, out
    assert [task["path"] for task in pc.snapshot()["tasks"]] == ["\\OneDrive Reporting"]
    code, out = pc.run(broken.format("OneDrive Leftover"))
    assert code == 1 and "no such task" in out, out
    assert out.splitlines()[-1] == "RESULT: FAILED (1): task \\OneDrive Leftover", out


def test_a_task_that_disappears_before_it_is_disabled_is_a_failure(pc):
    code, out = pc.run("function Set-Service { param($Name, $StartupType) $global:Tasks = @()\n"
                       "$global:Services[$Name].StartType = $StartupType }\n")
    assert code == 1 and "no such task" in out, out
    assert out.splitlines()[-1] == "RESULT: FAILED (1): task \\OneDrive Reporting", out


def test_a_task_that_disappears_after_it_was_disabled_is_off(pc):
    code, out = pc.run("function Start-Process { $global:Explorer = $true; $global:Tasks = @() }\n")
    assert code == 0 and "ok task \\OneDrive Reporting" in out, out


def test_a_task_that_cannot_be_read_back_is_a_failure(pc):
    code, out = pc.run("function Start-Process { $global:Explorer = $true\n"
                       "$global:TaskError = 'GetTasks \\Vendor\\Deep' }\n")
    assert code == 1 and "could not be read back: the scheduled tasks could not be read (\\Vendor\\Deep): " in out, out
    assert out.splitlines()[-1] == "RESULT: FAILED (1): task \\OneDrive Reporting", out


def test_the_real_task_helpers_find_disable_and_read_back_one_hidden_task():
    """Real Task Scheduler. The name match is replaced, so the runner's own OneDrive tasks never match."""
    found = [re.findall(rf"^function {name}\b.*?^}}\n", SCRIPT, re.S | re.M) for name in (
        "Get-TaskValue", "Get-TaskItems", "Get-TaskRoot", "Get-FolderTasks", "Get-OneDriveTasks",
        "Disable-OneDriveTask")]
    assert [len(one) for one in found] == [1] * 6 and SCRIPT.count("-like 'OneDrive*'") == 1
    helpers = "".join(one[0] for one in found)
    outer = "remoteos-test-" + secrets.token_hex(8)
    assert "-like 'OneDrive*'" in helpers
    helpers = helpers.replace("-like 'OneDrive*'", f"-like '{outer}*'")
    inner = rf"\{outer}\inner"
    path = rf"{inner}\{outer} task"
    connect = ("$ErrorActionPreference='Stop'\n$service = New-Object -ComObject Schedule.Service\n"
               "[void]$service.Connect()\n$root = $service.GetFolder('\\')\n")
    try:
        # No trigger and no start on demand: these tasks never run
        got = powershell(connect + helpers + f"""
$inner = $root.CreateFolder('{outer}').CreateFolder('inner')
foreach ($name in '{outer} task', 'other {outer}') {{
    $new = $service.NewTask(0)
    $new.Settings.Hidden = $true
    $new.Settings.AllowDemandStart = $false
    $new.Settings.Enabled = $true
    $action = $new.Actions.Create(0)
    $action.Path = 'cmd.exe'
    $action.Arguments = '/c exit 0'
    [void]$inner.RegisterTaskDefinition($name, $new, 2, $null, $null, 3)
}}
ConvertTo-Json -Compress -InputObject @(Get-OneDriveTasks)
Disable-OneDriveTask {q(path)}
ConvertTo-Json -Compress -InputObject @(Get-OneDriveTasks)
$fresh = New-Object -ComObject Schedule.Service
[void]$fresh.Connect()
foreach ($name in '{outer} task', 'other {outer}') {{
    $task = $fresh.GetFolder({q(inner)}).GetTask($name)
    ConvertTo-Json -Compress -InputObject @($task.Enabled, (([xml]$task.Xml).Task.Settings.Hidden -eq 'true'))
}}
[void]$inner.DeleteTask('{outer} task', 0)
ConvertTo-Json -Compress -InputObject @(Get-OneDriveTasks)
try {{ Disable-OneDriveTask {q(path)}; '"no error"' }} catch {{ '"an error"' }}
""")
    finally:
        left = powershell(connect + f"""
function Remove-Folder($Parent, $Folder) {{
    foreach ($task in @($Folder.GetTasks(1))) {{ [void]$Folder.DeleteTask($task.Name, 0) }}
    foreach ($child in @($Folder.GetFolders(0))) {{ Remove-Folder $Folder $child }}
    [void]$Parent.DeleteFolder($Folder.Name, 0)
}}
foreach ($one in @($root.GetFolders(0))) {{ if ($one.Name -eq '{outer}') {{ Remove-Folder $root $one }} }}
"left: $(@($root.GetFolders(0) | Where-Object {{ $_.Name -eq '{outer}' }}).Count)"
""")
    assert left == "left: 0"
    task = {"name": f"{outer} task", "path": path}
    assert [json.loads(line) for line in got.splitlines() if line] == [
        [{**task, "enabled": True, "state": 3}], [{**task, "enabled": False, "state": 1}],
        [False, True], [True, True], [], "an error"], got


@pytest.mark.parametrize("remove", ["throw 'denied'", ""])
def test_an_autostart_entry_is_called_removed_only_when_it_is_gone(pc, remove):
    code, out = pc.run(f"function Remove-ItemProperty {{ {remove} }}\n")
    assert code == 1 and "removed autostart" not in out and "OneDrive" in pc.run_names()


def test_the_snapshot_holds_the_services_that_a_forced_stop_also_stops(pc):
    code, out = pc.run("$global:Services['SysMain'] | Add-Member NoteProperty DependentServices "
                       "@([pscustomobject]@{ Name = 'Child'; Status = 'Running'; StartType = 'Manual' })\n")
    assert code == 0, out
    services = {entry["name"]: entry for entry in pc.snapshot()["services"]}
    assert services["SysMain"]["dependents"] == [{"name": "Child", "status": "Running", "startType": "Manual"}]
    assert services["WSearch"]["dependents"] == []


def test_a_missing_service_is_already_off(pc):
    code, out = pc.run("$global:Services.Remove('SysMain')\n")
    assert code == 0, out
    services = {entry["name"]: entry for entry in pc.snapshot()["services"]}
    assert services["SysMain"]["exists"] is False


def test_hibernation_is_set_before_it_is_turned_off(pc):
    code, out = pc.run("function Get-CimInstance { [Console]::Out.WriteLine(($global:Calls -join '|')); throw 'x' }\n")
    assert code == 0, out
    trace = next(line for line in out.splitlines() if "powercfg /hibernate off" in line)
    for which in ("ac", "dc"):
        assert trace.index(f"hibernate-timeout-{which} 0") < trace.index("/hibernate off")


def test_the_new_values_are_set(pc):
    assert pc.run()[0] == 0
    number = winreg.REG_DWORD
    assert pc.get(r"HKCU\Control Panel\Desktop", "ScreenSaveActive") == {"ScreenSaveActive": ("0", winreg.REG_SZ)}
    for browser in (r"\Google\Chrome", r"\Microsoft\Edge"):
        assert pc.get(POLICIES + browser, "DefaultNotificationsSetting", "PasswordManagerEnabled") == {
            "DefaultNotificationsSetting": (2, number), "PasswordManagerEnabled": (0, number)}
    name = "CreateDesktopShortcutDefault"
    assert pc.get(POLICIES + r"\Microsoft\EdgeUpdate", name) == {name: (0, number)}
    names = ["SoftLandingEnabled", "SystemPaneSuggestionsEnabled", "SilentInstalledAppsEnabled",
             *(f"SubscribedContent-{one}Enabled" for one in (310093, 338388, 338389, 338393, 353694, 353696))]
    version = r"HKCU\Software\Microsoft\Windows\CurrentVersion"
    assert pc.get(version + r"\ContentDeliveryManager", *names) == {one: (0, number) for one in names}
    name = "ScoobeSystemSettingEnabled"
    assert pc.get(version + r"\UserProfileEngagement", name) == {name: (0, number)}


def _sites(pc, key: str) -> dict:
    return {name: value for name, value in pc.get(key, "1", "2", "3", "7").items() if value}


def test_without_sites_there_is_no_allow_list(pc):
    code, out = pc.run()
    assert code == 0 and "0 allowed site(s)" in out, out
    for key in SITE_KEYS:
        with pytest.raises(FileNotFoundError):
            pc.get(key, "1")


@pytest.mark.parametrize("before", [{}, {"7": SITE}, {"1": OTHER, "2": SITE}])
def test_the_approved_sites_are_the_only_allowed_ones(pc, before):
    for key in SITE_KEYS if before else []:
        pc.set(key, {name: (site, winreg.REG_SZ) for name, site in before.items()})
    code, out = pc.run(sites=f"{SITE} {OTHER}")
    assert code == 0 and "2 allowed site(s)" in out, out
    for key in SITE_KEYS:
        found = _sites(pc, key)
        assert found["1"] == (SITE, winreg.REG_SZ) and found["2"] == (OTHER, winreg.REG_SZ)
        assert {value[0] for value in found.values()} == {SITE, OTHER}
    snapshot = pc.snapshot()
    assert sorted((entry["name"], entry["value"]) for entry in snapshot["allowedSites"]) == sorted(
        list(before.items()) * 2)
    new = [entry for entry in snapshot["registry"] if "NotificationsAllowedForUrls" in entry["path"]]
    assert len(new) == 4 and all(entry["exists"] is (entry["name"] in before) for entry in new)


@pytest.mark.parametrize("key", SITE_KEYS)
@pytest.mark.parametrize("sites", ["", OTHER])
def test_a_site_that_is_allowed_now_but_was_not_given_stops_the_run(pc, key, sites):
    pc.set(key, {"1": (SITE, winreg.REG_SZ)})
    code, out = pc.run("function Set-Service { [Console]::Out.WriteLine('RAN') }\n", sites=sites)
    assert code == 1 and "no setting was changed" in out and "RAN" not in out, out
    assert "1 site(s)" in out and SITE not in out and "tell the owner" in out
    assert _sites(pc, key) == {"1": (SITE, winreg.REG_SZ)} and "OneDrive" in pc.run_names()
    assert not list(pc.data.rglob("*.json"))


LISTS = [rf"{hive}\SOFTWARE\Policies\{browser}\Notifications" for hive in ("HKLM", "HKCU")
         for browser in (r"Google\Chrome", r"Microsoft\Edge")]


def _stopped(pc, sites: str, *secret: str) -> str:
    code, out = pc.run("function Set-Service { [Console]::Out.WriteLine('RAN') }\n", sites=sites)
    assert code == 1 and "no setting was changed" in out and "RAN" not in out and "tell the owner" in out, out
    assert not [text for text in secret if text in out] and not list(pc.data.rglob("*.json"))
    return out


@pytest.mark.parametrize("sites", ["", SITE])
@pytest.mark.parametrize("key", LISTS)
def test_an_allowed_site_that_was_not_approved_stops_the_run_in_both_hives(pc, key, sites):
    pc.set(key + "AllowedForUrls", {"1": (OTHER, winreg.REG_SZ)})
    assert f"{pc.root}\\{key}AllowedForUrls" in _stopped(pc, sites, OTHER)
    assert pc.get(key + "AllowedForUrls", "1") == {"1": (OTHER, winreg.REG_SZ)}


@pytest.mark.parametrize("site", [SITE, "*", "[*.]example.test", "https://unrelated.test"])
@pytest.mark.parametrize("key", LISTS)
def test_a_blocked_list_stops_a_run_with_approved_sites(pc, key, site):
    # Any pattern: the script does not work out which sites a pattern covers
    pc.set(key + "BlockedForUrls", {"1": (site, winreg.REG_SZ)})
    assert f"{pc.root}\\{key}BlockedForUrls" in _stopped(pc, SITE, "unrelated", "example.test")


def test_lists_that_do_not_conflict_are_saved_and_left_as_they_are(pc):
    blocked, allowed = LISTS[1] + "BlockedForUrls", LISTS[2] + "AllowedForUrls"
    pc.set(blocked, {"1": (OTHER, winreg.REG_SZ)})
    code, out = pc.run()  # no approved site, so a blocked one cannot conflict
    assert code == 0, out
    assert [entry["value"] for entry in pc.snapshot()["blockedSites"]] == [OTHER]
    assert pc.get(blocked, "1") == {"1": (OTHER, winreg.REG_SZ)}
    write_values(winreg.HKEY_CURRENT_USER, f"{pc.key}\\{blocked}", {"1": None})
    pc.set(allowed, {"5": (SITE, winreg.REG_SZ)})
    code, out = pc.run(sites=SITE)
    assert code == 0 and pc.get(allowed, "5", "1") == {"5": (SITE, winreg.REG_SZ), "1": None}, out


@pytest.mark.parametrize("form", [
    "https://app.example.test", "app.example.test:443", "[*.]app.example.test", SITE + "/", SITE.upper()])
def test_another_form_of_the_approved_site_is_another_entry(pc, form):
    pc.set(SITE_KEYS[0], {"1": (form, winreg.REG_SZ)})
    _stopped(pc, SITE, "app.example.test", "APP.EXAMPLE.TEST")


@pytest.mark.parametrize("name", ["AllowedForUrls", "BlockedForUrls"])
def test_a_conflict_that_appears_during_the_run_is_a_failure(pc, name):
    key = q(f"{pc.root}\\{LISTS[3]}{name}")
    code, out = pc.run(f"function Start-Process {{ $global:Explorer = $true; New-Item {key} -Force | Out-Null\n"
                       f"Set-ItemProperty {key} '9' '{OTHER}' }}\n", sites=SITE)
    assert code == 1 and "FAILED allowed notification sites" in out and OTHER not in out, out


def test_a_site_that_did_not_stick_is_a_failure(pc):
    code, out = pc.run("function New-ItemProperty { }\n", sites=SITE)
    assert code == 1 and "FAILED allowed notification sites" in out, out


@pytest.mark.parametrize("sites", [
    "https://a.test", "http://a.test:80", "https://a.test:443/", "https://*:443", "https://[*.]a.test:443",
    "https://a.test:0", "https://a.test:65536", "https://A.test:443", "https://" + "a" * 89 + ":443",
    f"{SITE} x", " ".join(f"https://a{n}.test:443" for n in range(6)), "https://a.test:443\n",
])
def test_a_wrong_site_changes_nothing(pc, sites):
    code, out = pc.run("function Set-Service { [Console]::Out.WriteLine('RAN') }\n", sites=sites)
    assert code == 1 and "no setting was changed" in out and "RAN" not in out and "a.test" not in out, out
    assert not list(pc.data.iterdir()) and not pc.policy_exists()


# --- the skill's check of the sites that are allowed now --------------------------------------------


def _check_sites(tmp_path, root: str, prelude: str = "") -> tuple[int, list[str], str]:
    """Run the skill's own block as the Shell tool does. -> exit code, output lines, all of the output"""
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("<!-- notification sites -->", 1)[1].split("```powershell\n", 1)[1].split("```", 1)[0]
    folder = "[Environment]::GetFolderPath('LocalApplicationData')"
    assert block.count(folder) == 1
    script = prelude + redirect(block.replace(folder, q(tmp_path)), root)
    result = subprocess.run(powershell_argv(script), capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120, stdin=subprocess.DEVNULL)
    return result.returncode, result.stdout.splitlines(), result.stdout + result.stderr


def _preferences(tmp_path, browser: str, name: str, text: str):
    path = tmp_path / browser / "User Data" / name / "Preferences"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _settings(notifications: object) -> str:
    return json.dumps({"profile": {"content_settings": {"exceptions": {"notifications": notifications}}}})


GOOD = _settings({f"{SITE},*": {"setting": 1}})
COMPLETE = "COMPLETE: every part was read"


def test_the_skill_lists_only_the_sites_and_the_policy_lists(pc, tmp_path):
    def preferences(setting: dict) -> str:
        # Two keys that differ only in case, and more than 2 MB: ConvertFrom-Json stops at both
        return json.dumps({"a": 1, "A": 2, "filler": "x" * 3_000_000, "account_info": [{"email": "private@x.test"}],
                           "profile": {"content_settings": {"exceptions": {
                               "geolocation": {"https://private.test:443,*": {"setting": 1}},
                               "notifications": setting}}}})

    _preferences(tmp_path, "Google/Chrome", "Default", preferences({
        f"{SITE},*": {"setting": 1}, "https://blocked.test:443,*": {"setting": 2}, "https://old.test:443,*": {}}))
    _preferences(tmp_path, "Google/Chrome", "Profile 2", preferences({f"{OTHER},*": {"setting": 1}}))
    _preferences(tmp_path, "Microsoft/Edge", "Default", '{"profile": {}}')
    (tmp_path / "Google/Chrome/User Data/Crashpad").mkdir()
    lists = {}
    for number, (hive, where) in enumerate((("HKLM", "machine"), ("HKCU", "user"))):
        for word, name in (("allowed", "NotificationsAllowedForUrls"), ("blocked", "NotificationsBlockedForUrls")):
            site = f"https://{word}-{where}.test"
            pc.set(rf"{hive}\SOFTWARE\Policies\Microsoft\Edge\{name}", {str(number): (site, winreg.REG_SZ)})
            lists[f"Microsoft\\Edge: {word} by {where} policy: {site}"] = True
    code, lines, out = _check_sites(tmp_path, pc.root)
    assert code == 0 and lines == [
        f"Google\\Chrome: allowed: {SITE},*", f"Google\\Chrome: allowed: {OTHER},*", "Google\\Chrome: profiles read: 2",
        "Microsoft\\Edge: profiles read: 1", *lists, COMPLETE], out


def test_the_skill_says_when_a_browser_has_no_profile(pc, tmp_path):
    code, lines, out = _check_sites(tmp_path, pc.root)
    assert code == 0 and lines == [
        "Google\\Chrome: profiles read: 0", "Microsoft\\Edge: profiles read: 0", COMPLETE], out


MARKER = "PRIVATE-MARKER"


@pytest.mark.parametrize("text", [
    '{"account": "%s", "profile": {"content_settings": {"exc' % MARKER, "%s" % MARKER, "",
    json.dumps([MARKER]), json.dumps(MARKER), json.dumps({"profile": MARKER}), json.dumps({"profile": None}),
    json.dumps({"profile": {"content_settings": [MARKER]}}), _settings([MARKER]), _settings(MARKER),
    _settings({"https://first.test:443,*": {"setting": 1}, "https://x.test:443,*": MARKER}),
    _settings({"https://first.test:443,*": {"setting": 1}, "https://x.test:443,*": {"setting": MARKER}}),
])
def test_the_skill_never_prints_a_damaged_profile(pc, tmp_path, text):
    _preferences(tmp_path, "Google/Chrome", "Default", text)
    _preferences(tmp_path, "Google/Chrome", "Profile 2", GOOD)
    code, lines, out = _check_sites(tmp_path, pc.root)
    assert code == 1 and MARKER not in out and str(tmp_path) not in out and "first.test" not in out, out
    assert lines == ["Google\\Chrome: one profile could not be read", f"Google\\Chrome: allowed: {SITE},*",
                     "Google\\Chrome: profiles read: 1", "Microsoft\\Edge: profiles read: 0",
                     "NOT COMPLETE: 1 part(s) could not be read"] and out.splitlines() == lines


def test_the_net_error_for_damaged_json_really_holds_the_text(tmp_path):
    """Why the skill never prints an exception: without this, the test above could pass for another reason."""
    out = powershell("Add-Type -AssemblyName System.Web.Extensions\n"
                     "$json = New-Object Web.Script.Serialization.JavaScriptSerializer\n"
                     "try { [void]$json.DeserializeObject('{\"a\": \"" + MARKER + "\", \"b\"') } "
                     "catch { $_.Exception.ToString().Contains('" + MARKER + "') }")
    assert out == "True"


def test_the_skill_says_when_a_profile_is_locked(pc, tmp_path):
    path = _preferences(tmp_path, "Microsoft/Edge", "Default", GOOD)
    code, lines, out = _check_sites(
        tmp_path, pc.root, f"$held = New-Object IO.FileStream({q(path)}, [IO.FileMode]::Open, "
        "[IO.FileAccess]::ReadWrite, [IO.FileShare]::None)\n")
    assert code == 1 and "Microsoft\\Edge: one profile could not be read" in lines, out
    assert lines[-1] == "NOT COMPLETE: 1 part(s) could not be read" and str(tmp_path) not in out and SITE not in out


@pytest.mark.parametrize(("breaks", "says"), [
    ("function Get-ChildItem", "Google\\Chrome: the profiles could not be listed"),
    ("function Get-Item", "Google\\Chrome: a policy list could not be read"),
    ("function Add-Type", "NOT COMPLETE: the check could not start"),
])
def test_no_other_error_of_the_check_is_printed(pc, tmp_path, breaks, says):
    _preferences(tmp_path, "Google/Chrome", "Default", GOOD)
    pc.set(SITE_KEYS[0], {"1": (SITE, winreg.REG_SZ)})
    code, lines, out = _check_sites(tmp_path, pc.root, f"{breaks} {{ throw '{MARKER}' }}\n")
    assert code == 1 and says in lines and lines[-1].startswith("NOT COMPLETE: "), out
    assert MARKER not in out and str(tmp_path) not in out and out.splitlines() == lines


def _native(body: str) -> str:
    return powershell("$ErrorActionPreference='Stop'\n" + native_class(SCRIPT, "ShopPcSystem") + "\n" + body)


def test_the_real_native_class_reads_every_power_setting_of_the_active_plan():
    table = re.search(r"\$idle = \[ordered\]@\{.*?\n\}", SCRIPT, re.S)
    assert table
    got = _native(table[0] + """
$s = [ShopPcSystem]::ActiveScheme()
"$s"
foreach ($which in $idle.Keys) { foreach ($ac in $true, $false) {
    "$which $ac $([ShopPcSystem]::PowerValue($s, $idle[$which][0], $idle[$which][1], $ac))"
} }
""").splitlines()
    assert got[0] in powershell("powercfg /getactivescheme").lower()
    read = [line.split() for line in got[1:]]
    assert [line[:2] for line in read] == [
        [which, ac] for which in ("standby", "hibernate", "monitor") for ac in ("True", "False")]
    assert all(int(line[2]) >= 0 for line in read), got  # -1 = Windows has no such setting


def test_the_high_performance_plan_is_the_one_windows_names():
    [guid] = re.findall(r"^\$high = '([^']+)'", SCRIPT, re.M)
    aliases = powershell("powercfg /aliases").lower()
    assert any(line.split() == [guid, "scheme_min"] for line in aliases.splitlines()), aliases


def test_the_visual_effects_value_alone_leaves_an_animation_on_and_the_native_call_turns_it_off():
    """Why optimize.ps1 does not stop at VisualFXSetting=2. Client area animation, put back at the end."""
    key = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects"
    got = _native(f"""
Add-Type -Namespace T -Name Spi -MemberDefinition '[DllImport("user32.dll", SetLastError=true)]
public static extern bool SystemParametersInfoW(uint a, uint p, IntPtr v, uint w);'
$get = 0x1042; $set = 0x1043
$was = [ShopPcSystem]::Animation($get)
$existed = Test-Path {q(key)}
$old = (Get-ItemProperty {q(key)} -ErrorAction SilentlyContinue).VisualFXSetting
try {{
    if (-not [T.Spi]::SystemParametersInfoW($set, 0, [IntPtr]1, 0)) {{ throw 'cannot turn it on' }}
    if (-not (Test-Path {q(key)})) {{ New-Item {q(key)} -Force | Out-Null }}
    New-ItemProperty {q(key)} VisualFXSetting -Value 2 -PropertyType DWord -Force | Out-Null
    $value = [ShopPcSystem]::Animation($get)
    [ShopPcSystem]::AnimationOff($get)
    $native = [ShopPcSystem]::Animation($get)
}} finally {{
    [void][T.Spi]::SystemParametersInfoW($set, 0, [IntPtr][int]$was, 1)
    if (-not $existed) {{ Remove-Item {q(key)} }}
    elseif ($null -eq $old) {{ Remove-ItemProperty {q(key)} VisualFXSetting }}
    else {{ New-ItemProperty {q(key)} VisualFXSetting -Value $old -PropertyType DWord -Force | Out-Null }}
}}
"$value $native $([ShopPcSystem]::Animation($get) -eq $was)"
""")
    assert got == "True False True"


@pytest.mark.parametrize(("guid", "alias"), [
    ("238c9fa8-0aad-41ed-83f4-97be242c8f20", "sub_sleep"),
    ("29f6c1db-86da-48c5-9fdb-f2b67b1f44da", "standbyidle"),
    ("9d7815a6-7ee4-497e-8888-515a05f02364", "hibernateidle"),
    ("7516b95f-f776-4464-8c53-06167f40cc99", "sub_video"),
    ("3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", "videoidle"),
])
def test_the_power_settings_are_the_ones_windows_names(guid, alias):
    """The fake had the same wrong hibernate GUID as the script, so only the real aliases can prove them."""
    aliases = powershell("powercfg /aliases").lower()
    assert any(line.split() == [guid, alias] for line in aliases.splitlines()), aliases
    assert f"'{guid}'" in SCRIPT


def test_the_native_call_turns_the_screensaver_off_for_this_session_and_in_the_registry():
    """Both the running session and the stored value are put back at the end."""
    key, name = r"Control Panel\Desktop", "ScreenSaveActive"
    before = read_values(winreg.HKEY_CURRENT_USER, key, (name,))
    try:
        got = _native("""
Add-Type -Namespace T -Name Spi -MemberDefinition '[DllImport("user32.dll", SetLastError=true)]
public static extern bool SystemParametersInfoW(uint a, uint p, IntPtr v, uint w);'
$was = [ShopPcSystem]::Animation(0x10)
try {
    [ShopPcSystem]::AnimationOff(0x10)
    "$([ShopPcSystem]::Animation(0x10)) $((Get-ItemProperty 'HKCU:\\Control Panel\\Desktop').ScreenSaveActive)"
} finally {
    if (-not [T.Spi]::SystemParametersInfoW(0x11, [uint32][int]$was, [IntPtr]::Zero, 0)) { throw 'not put back' }
}
if ([ShopPcSystem]::Animation(0x10) -ne $was) { throw 'not put back' }
""")
    finally:
        write_values(winreg.HKEY_CURRENT_USER, key, before)
    assert got == "False 0" and read_values(winreg.HKEY_CURRENT_USER, key, (name,)) == before


def test_the_script_is_ascii_and_fits_a_shell_call():
    assert SCRIPT.isascii()
    assert len(SCRIPT) + SCRIPT.count('"') < 30000  # sent as the Shell tool's command: Windows' limit is 32 767
