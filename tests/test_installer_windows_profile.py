"""install.ps1: the desktop user's profile folder (#167), static checks on the Linux job.

The folder was guessed as C:\\Users\\<account name> and, when that folder did not exist, taken from
$env:USERPROFILE, the profile of the account RUNNING the installer. On a notebook whose desktop
user's folder has another name, run elevated by another admin, config.json, start-remoteos.vbs
and PYTHONUSERBASE went into the admin's profile while the RemoteOSMCP task ran as the desktop
user: /health never answered and the install failed with nothing to roll back.

The lookup itself (account -> SID -> ProfileList) runs in real PowerShell 5.1:
tests_windows/test_install_ps1_profile.py. The uninstaller had the same guess and deleted the running
admin's folder; its whole run is in tests_windows/test_uninstall_ps1.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_installer_windows_key import _STATE_CHANGES, _code_lines, _flow_lines, _function_code, _function_names


def test_no_profile_folder_is_guessed_from_the_account_name() -> None:
    guesses = [(n, line) for n, line in _code_lines() if "C:\\Users\\$desktopUser" in line]
    assert guesses == [], f"a profile guessed from the name: {guesses}"


def test_the_profile_comes_from_the_account_s_sid() -> None:
    assert "Get-RemoteOSProfilePath" in _function_names()
    code = "\n".join(_function_code("Get-RemoteOSProfilePath"))
    assert "Get-RemoteOSAccount $User" in code, code
    assert "Microsoft\\Windows NT\\CurrentVersion\\ProfileList" in code, code
    assert "ProfileImagePath" in code, code
    assert "ExpandEnvironmentVariables" in code, code


def _profile_block() -> list[tuple[int, str]]:
    flow = _flow_lines()
    start = next(i for i, (_, line) in enumerate(flow) if line == "if (-not $desktopProfile) {")
    end = next(i for i in range(start + 1, len(flow)) if flow[i][1] == "}")
    return flow[start:end + 1]


def test_the_running_admin_s_profile_is_used_only_for_the_running_user() -> None:
    flow = [line for _, line in _flow_lines()]
    assigned = [i for i, line in enumerate(flow) if line.startswith("$desktopProfile =")]
    assert [flow[i] for i in assigned] == ["$desktopProfile = $env:USERPROFILE",
                                          "$desktopProfile = Get-RemoteOSProfilePath $desktopUser"], assigned
    assert flow[assigned[0] - 1] == "if ($env:USERNAME -ieq $desktopUser) {", flow[assigned[0] - 1]
    assert flow[assigned[1] - 1] == "} else {", flow[assigned[1] - 1]
    assert not any("Test-Path $desktopProfile" in line for line in flow), "the old folder-exists fallback is back"


def test_no_profile_for_the_desktop_user_stops_the_run_before_any_change() -> None:
    block = _profile_block()
    lines = [line for _, line in block]
    assert lines[-2] == "Exit-RemoteOSInstaller -Code 1 -Pause $pauseOnExit", lines
    assert any("nothing was changed" in line for line in lines), lines
    changes = [n for n, line in _flow_lines() if any(change in line for change in _STATE_CHANGES)]
    assert block[0][0] < min(changes), (block[0][0], min(changes))
    config = next(n for n, line in _flow_lines() if line == '$ConfigDir = "$desktopProfile\\.remoteos-mcp"')
    assert block[-1][0] < config, (block[-1][0], config)



ROOT = Path(__file__).parent.parent
SHARED = ("Get-RemoteOSAccount", "Get-RemoteOSProfilePath", "Get-RemoteOSDesktopUser", "Test-RemoteOSLink",
          "Remove-RemoteOSTree")


def _function(text: str, name: str) -> str:
    found = re.findall(rf"^function {name}\b.*?^}}\n", text, re.S | re.M)
    assert len(found) == 1, (name, len(found))
    return found[0]


@pytest.mark.parametrize("name", SHARED)
def test_the_uninstaller_s_function_is_the_installer_s(name) -> None:
    ours, theirs = ((ROOT / file).read_text(encoding="ascii") for file in ("uninstall.ps1", "install.ps1"))
    assert _function(ours, name) == _function(theirs, name)


def test_the_uninstaller_never_guesses_a_profile() -> None:
    text = (ROOT / "uninstall.ps1").read_text(encoding="ascii")
    lines = [line.strip() for line in text.splitlines() if not line.strip().startswith("#")]
    assert not any("C:\\Users" in line or "Fallback" in line for line in lines)
    own = lines.index("$desktopProfile = $env:USERPROFILE")
    assert text.count("$env:USERPROFILE") == 1
    assert lines[own - 1:own + 4] == ["if ($env:USERNAME -ieq $desktopUser) {", "$desktopProfile = $env:USERPROFILE",
                                      "} else {", "$desktopProfile = Get-RemoteOSProfilePath $desktopUser", "}"]


def test_the_uninstaller_stops_before_its_first_change_when_there_is_no_profile() -> None:
    text = (ROOT / "uninstall.ps1").read_text(encoding="ascii")
    block = text.split("if (-not $desktopProfile) {\n", 1)[1].split("\n}\n", 1)[0]
    assert "nothing was changed on this box" in block and block.splitlines()[-1].strip().startswith(
        "Exit-RemoteOSUninstaller")
    assert "exit 1" in _function(text, "Exit-RemoteOSUninstaller")
    # Nobody at the console: the account of the server's task or a stop, never the admin who runs this (#167 review)
    assert "$desktopUser = $env:USERNAME" not in text
    unknown = text.split("if (-not $desktopUser) {\n")
    assert len(unknown) == 3 and "Get-ScheduledTask" in unknown[1] and "RemoteOSMCP" in unknown[1]
    assert unknown[2].split("\n}\n", 1)[0].splitlines()[-1].strip() == "Exit-RemoteOSUninstaller"
    flow = text.index("if (-not $desktopProfile) {")
    for change in ("schtasks /End", "Stop-Process -Id", "Unregister-ScheduledTask", "Remove-NetFirewallRule",
                   "Remove-RemoteOSTree $folder"):
        assert flow < text.index(change), change
