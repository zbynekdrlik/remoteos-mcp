"""uninstall.ps1 in real Windows PowerShell 5.1 (#167): whose folders it deletes.

The whole script runs. Every command that would change the runner is a function that only prints its name, the
profiles and ProgramData are folders of the test, and the ProfileList is a key of the test's own under HKCU. The
running account is always the runner's: a test that needs "another administrator" gives the child another USERNAME
and USERPROFILE, which is what the script compares and falls back to.

The one exception is the test of the old product's second task (#204): it registers a real scheduled task and runs the
real clean-up line, which also removes a real `WinRemoteMCP` task of the machine that runs it.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest
from test_install_ps1_key import _q

UNINSTALLER = Path(__file__).parent.parent / "uninstall.ps1"
INSTALLER = Path(__file__).parent.parent / "install.ps1"
PROFILE_LIST = r"HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
FAKES = """
function query { $env:REMOTEOS_TEST_SESSIONS -split '\\|' }
function schtasks { Write-Host 'CHANGE schtasks' }
function Get-CimInstance { }
function Get-ScheduledTask { param($TaskName, $TaskPath)
    $user = $env:REMOTEOS_TEST_TASK_USER
    if ($user) { [pscustomobject]@{ Principal = [pscustomobject]@{ UserId = $user } } } }
function Stop-Process { Write-Host 'CHANGE Stop-Process' }
function Unregister-ScheduledTask { Write-Host 'CHANGE Unregister-ScheduledTask' }
function Remove-NetFirewallRule { Write-Host 'CHANGE Remove-NetFirewallRule' }
function Read-Host { 'n' }
"""


def _run(script: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                          env={**os.environ, **env})


class Box:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.root = f"HKCU:\\Software\\RemoteOSTest-{uuid.uuid4().hex}"
        # A folder that is not named after its account, and the other administrator's
        self.desktop, self.admin = tmp_path / "Users" / "desk.PC-7", tmp_path / "Users" / "otheradmin"
        self.data = tmp_path / "ProgramData"
        for folder in (self.desktop, self.admin):
            for name in (".remoteos-mcp", ".winremote-mcp"):
                (folder / name).mkdir(parents=True)
                (folder / name / "config.json").write_text("{}")
        (self.data / "remoteos-mcp").mkdir(parents=True)

    def uninstall(self, desktop_user: str, running_user: str, profile: Path | None,
                  task_user: str = "") -> subprocess.CompletedProcess:
        """*desktop_user* "" = nobody at the console, *task_user* = the account of the server's task, *profile* = the
        folder that the ProfileList names for the runner's own SID (None = no entry)."""
        console = f"|>{desktop_user}  console  1  Active" if desktop_user else "| otheradmin  rdp-tcp#1  2  Active"
        text = UNINSTALLER.read_text(encoding="utf-8")
        assert text.count(PROFILE_LIST) == 1
        entry = "" if profile is None else f"""
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$key = New-Item -Path {_q(self.root)} -Name $sid -Force
New-ItemProperty -Path $key.PSPath -Name ProfileImagePath -Value {_q(profile)} | Out-Null
"""
        setup, script, clean = (self.tmp / f"{name}.ps1" for name in ("setup", "uninstall", "clean"))
        setup.write_text("$ErrorActionPreference = 'Stop'\n"
                         f"New-Item -Path {_q(self.root)} -Force | Out-Null\n{entry}", encoding="utf-8-sig")
        script.write_text(FAKES + text.replace(PROFILE_LIST, self.root), encoding="utf-8-sig")
        clean.write_text(f"Remove-Item -LiteralPath {_q(self.root)} -Recurse -Force", encoding="utf-8-sig")
        try:
            made = _run(setup)
            assert made.returncode == 0, made.stdout + made.stderr
            return _run(script, USERNAME=running_user, USERPROFILE=str(self.admin), ProgramData=str(self.data),
                        REMOTEOS_TEST_SESSIONS=" USERNAME  SESSIONNAME  ID  STATE" + console,
                        REMOTEOS_TEST_TASK_USER=task_user)
        finally:
            _run(clean)

    def left(self) -> set[str]:
        """The folders that are still there, as '<profile>/<folder>'."""
        found = {f"{profile.name}/{name}" for profile in (self.desktop, self.admin)
                 for name in (".remoteos-mcp", ".winremote-mcp") if (profile / name / "config.json").exists()}
        return found | ({"data"} if (self.data / "remoteos-mcp").exists() else set())


ALL = {"desk.PC-7/.remoteos-mcp", "desk.PC-7/.winremote-mcp", "otheradmin/.remoteos-mcp",
       "otheradmin/.winremote-mcp", "data"}


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_another_admin_removes_the_desktop_user_s_folders_never_the_admin_s(box):
    result = box.uninstall(os.environ["USERNAME"], "otheradmin", box.desktop)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Uninstall complete" in result.stdout and "CHANGE Unregister-ScheduledTask" in result.stdout
    assert box.left() == {"otheradmin/.remoteos-mcp", "otheradmin/.winremote-mcp"}, result.stdout


@pytest.mark.parametrize("case", ["no entry", "folder gone", "no such account"])
def test_no_profile_of_the_desktop_user_stops_it_before_the_first_change(box, case):
    user = "remoteos-no-such-user-167" if case == "no such account" else os.environ["USERNAME"]
    result = box.uninstall(user, "otheradmin", box.tmp / "gone" if case == "folder gone" else None)
    assert result.returncode == 1 and "CHANGE" not in result.stdout, result.stdout + result.stderr
    assert f"No profile folder found for the desktop user {user}" in result.stdout
    assert "nothing was changed on this box" in result.stdout and "Uninstall complete" not in result.stdout
    assert box.left() == ALL


@pytest.mark.parametrize("form", ["{user}", "{computer}\\{user}"])
def test_with_nobody_at_the_console_the_server_s_task_names_the_user(box, form):
    user = form.format(user=os.environ["USERNAME"], computer=os.environ["COMPUTERNAME"])
    result = box.uninstall("", "otheradmin", box.desktop, task_user=user)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.left() == {"otheradmin/.remoteos-mcp", "otheradmin/.winremote-mcp"}, result.stdout


def test_with_nobody_at_the_console_and_no_task_nothing_is_removed(box):
    # The admin who runs it is no guess for the desktop user
    result = box.uninstall("", "otheradmin", box.desktop)
    assert result.returncode == 1 and "CHANGE" not in result.stdout, result.stdout + result.stderr
    assert "the desktop user is unknown" in result.stdout and "nothing was changed on this box" in result.stdout
    assert box.left() == ALL


def test_the_desktop_user_s_own_run_uses_its_own_profile(box):
    # No entry in the ProfileList: it is not needed for the account that runs the script
    user = os.environ["USERNAME"]
    result = box.uninstall(user, user, None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.left() == {"desk.PC-7/.remoteos-mcp", "desk.PC-7/.winremote-mcp"}, result.stdout


@pytest.mark.parametrize(("sessions", "expected"), [
    ([" USERNAME  SESSIONNAME  ID  STATE", ">foh  console  1  Active"], "foh"),
    ([" admin  rdp-tcp#1  2  Active", " foh  console  1  Active"], "foh"),
    ([">some user             console             1  Active      none   1/1/2026 8:00 AM"], "some user"),
    ([" foh  console  1  Disc"], ""),
    (["No User exists for *"], ""),
])
def test_the_desktop_user_is_the_one_at_the_console(tmp_path, sessions, expected):
    functions = re.findall(r"^function .*?^}\n", UNINSTALLER.read_text(encoding="utf-8"), re.S | re.M)
    script = tmp_path / "t.ps1"
    call = f"Get-RemoteOSDesktopUser @({', '.join(_q(line) for line in sessions)})"
    script.write_text("".join(functions) + f'Write-Host "<$({call})>"', encoding="utf-8-sig")
    result = _run(script)
    assert result.stdout.strip() == f"<{expected}>", result.stderr


@pytest.mark.parametrize("source", [INSTALLER, UNINSTALLER], ids=lambda path: path.name)
def test_the_old_product_s_second_task_goes_too(tmp_path, source):
    """#204: the old product's task also had this name. The real cmdlet, and the first name does not exist."""
    lines = re.findall(r'^Unregister-ScheduledTask .*"WinRemoteMCP".*$', source.read_text(encoding="utf-8"), re.M)
    assert len(lines) == 1
    script = tmp_path / "t.ps1"
    script.write_text(f"""
$ErrorActionPreference = 'Stop'
$name = 'WinRemote MCP Server'
$find = {{ @(Get-ScheduledTask | Where-Object TaskName -eq $name).Count }}
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit'
Register-ScheduledTask -TaskName $name -Action $action | Out-Null
try {{
    $before = & $find
    {lines[0]}
    Write-Host "<$before $(& $find)>"
}} finally {{
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
}}
""", encoding="utf-8-sig")
    result = _run(script)
    assert result.stdout.strip() == "<1 0>", result.stdout + result.stderr
