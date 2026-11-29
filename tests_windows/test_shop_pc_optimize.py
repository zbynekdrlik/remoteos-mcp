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
$global:Tasks = @([pscustomobject]@{ TaskName = 'OneDrive Reporting'; TaskPath = '\'; State = 'Ready' })
$global:Explorer = $true
function Get-Service { param($Name) $global:Services.Values | Where-Object { $_.Name -like $Name } }
function Set-Service { param($Name, $StartupType)
    [void]$global:Calls.Add("Set-Service"); $global:Services[$Name].StartType = $StartupType }
function Stop-Service { param($Name, [switch]$Force) $global:Services[$Name].Status = 'Stopped' }
function Get-ScheduledTask { $global:Tasks }
function Disable-ScheduledTask { param($TaskName, $TaskPath)
    $global:Tasks | Where-Object { $_.TaskName -eq $TaskName } | ForEach-Object { $_.State = 'Disabled' } }
function Get-Process { param($Name) if ($global:Explorer) { [pscustomobject]@{ Name = 'explorer' } } }
function Stop-Process { param($Name, [switch]$Force) $global:Explorer = $false }
function Start-Process { param($FilePath) $global:Explorer = $true }
function Start-Sleep { }
function Get-CimInstance { throw 'no counters here' }
$global:PowercfgFails = ''
function powercfg {
    $line = $args -join ' '; [void]$global:Calls.Add("powercfg $line"); $global:LASTEXITCODE = 0
    if ($global:PowercfgFails -and $line -like $global:PowercfgFails) { $global:LASTEXITCODE = 1; return }
    $standby = '29f6c1db-86da-48c5-9fdb-f2b67b1f44da'; $hibernate = '9d7815a6-7ee4-497e-8888-515a05a02364'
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
            sites: str = "") -> tuple[int, str]:
        script = redirect(settings_script("optimize.ps1", "optimize", sites), self.root)
        script = script.replace(r"C:\hiberfil.sys", str(self.tmp / "hiberfil.sys"))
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
    assert [(task["name"], task["state"]) for task in snapshot["tasks"]] == [("OneDrive Reporting", "Ready")]
    assert snapshot["activeScheme"] == "381b4222-f694-41f0-9685-ff5bb260df2e"
    assert len(snapshot["power"]) == 12 and all(entry["seconds"] == 1800 for entry in snapshot["power"])
    assert [entry["setting"] for entry in snapshot["power"]].count("monitor") == 4
    assert 0x0010 in [entry["action"] for entry in snapshot["animations"]]  # the screensaver
    for name in ("ScreenSaveActive", "DefaultNotificationsSetting", "PasswordManagerEnabled",
                 "ScoobeSystemSettingEnabled", "CreateDesktopShortcutDefault", "SubscribedContent-353696Enabled"):
        assert registry[name]["exists"] is False
    assert snapshot["allowedSites"] == []
    assert 0x1014 in [entry["action"] for entry in snapshot["animations"]]  # the selection fade
    assert snapshot["animations"] and all(entry["on"] for entry in snapshot["animations"])
    assert snapshot["hiberfil"] is False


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


@pytest.mark.parametrize("breaks", ["", "function Get-ScheduledTask { throw 'tasks cannot be read' }\n"])
def test_nothing_changes_when_the_snapshot_fails(pc, breaks):
    data = None
    if not breaks:
        blocked = pc.tmp / "a-file"
        blocked.write_text("x")
        data = str(blocked)
    calls = "\nfunction Set-Service { throw 'must not run' }\nfunction powercfg { [Console]::Out.WriteLine('RAN') }\n"
    code, out = pc.run(breaks + calls, data)
    assert code == 1 and "no setting was changed" in out and "RESULT: FAILED" in out, out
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
    ("function Disable-ScheduledTask { }\n", "OneDrive Reporting"),
    ("function Disable-ScheduledTask { $global:Tasks[0].State = 'Disabled'; throw (New-Object Exception '') }\n",
     "OneDrive Reporting"),
    ("function Disable-ScheduledTask { throw 'denied' }\n", "OneDrive Reporting"),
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


def _check_sites(tmp_path, root: str) -> str:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("<!-- notification sites -->", 1)[1].split("```powershell\n", 1)[1].split("```", 1)[0]
    folder = "[Environment]::GetFolderPath('LocalApplicationData')"
    assert block.count(folder) == 1
    return powershell(redirect(block.replace(folder, q(tmp_path)), root))


def test_the_skill_lists_only_the_sites_that_are_allowed_now(pc, tmp_path):
    def preferences(setting: dict) -> str:
        # Two keys that differ only in case, and more than 2 MB: ConvertFrom-Json stops at both
        return json.dumps({"a": 1, "A": 2, "filler": "x" * 3_000_000, "account_info": [{"email": "private@x.test"}],
                           "profile": {"content_settings": {"exceptions": {
                               "geolocation": {"https://private.test:443,*": {"setting": 1}},
                               "notifications": setting}}}})

    chrome, edge = tmp_path / "Google/Chrome/User Data", tmp_path / "Microsoft/Edge/User Data"
    for folder in (chrome / "Default", chrome / "Profile 2", chrome / "Crashpad", edge / "Default"):
        folder.mkdir(parents=True)
    (chrome / "Default" / "Preferences").write_text(preferences({
        f"{SITE},*": {"setting": 1}, "https://blocked.test:443,*": {"setting": 2}}), encoding="utf-8")
    (chrome / "Profile 2" / "Preferences").write_text(preferences({f"{OTHER},*": {"setting": 1}}), encoding="utf-8")
    (edge / "Default" / "Preferences").write_text('{"profile": {}}', encoding="utf-8")
    pc.set(SITE_KEYS[1], {"1": ("https://policy.example.test:443", winreg.REG_SZ)})
    assert _check_sites(tmp_path, pc.root).splitlines() == [
        "Google\\Chrome: profiles read: 2", f"Google\\Chrome: allowed: {SITE},*", f"Google\\Chrome: allowed: {OTHER},*",
        "Microsoft\\Edge: profiles read: 1", "Microsoft\\Edge: allowed by policy: https://policy.example.test:443"]


def test_the_skill_says_when_a_browser_has_no_profile(pc, tmp_path):
    assert _check_sites(tmp_path, pc.root).splitlines() == [
        "Google\\Chrome: profiles read: 0", "Microsoft\\Edge: profiles read: 0"]


def _native(body: str) -> str:
    return powershell("$ErrorActionPreference='Stop'\n" + native_class(SCRIPT, "ShopPcSystem") + "\n" + body)


def test_the_real_native_class_reads_the_active_power_plan():
    got = _native("""$s = [ShopPcSystem]::ActiveScheme()
$v = [ShopPcSystem]::PowerValue($s,
    '238c9fa8-0aad-41ed-83f4-97be242c8f20', '29f6c1db-86da-48c5-9fdb-f2b67b1f44da', $true)
"$s $v"
""")
    scheme, value = got.split()
    assert scheme in powershell("powercfg /getactivescheme").lower()
    assert int(value) >= -1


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


def test_the_screen_off_setting_is_the_one_windows_calls_videoidle():
    aliases = powershell("powercfg /aliases").lower()
    for guid, alias in (("7516b95f-f776-4464-8c53-06167f40cc99", "sub_video"),
                        ("3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", "videoidle")):
        assert f"'{guid}'" in SCRIPT and any(line.split() == [guid, alias] for line in aliases.splitlines()), aliases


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
