"""install.ps1: the desktop user's profile folder (#167), static checks on the Linux job.

The folder was guessed as C:\\Users\\<account name> and, when that folder did not exist, taken from
$env:USERPROFILE, the profile of the account RUNNING the installer. On a notebook whose desktop
user's folder has another name, run elevated by another admin, config.json, start-remoteos.vbs
and PYTHONUSERBASE went into the admin's profile while the RemoteOSMCP task ran as the desktop
user: /health never answered and the install failed with nothing to roll back.

The lookup itself (account -> SID -> ProfileList) runs in real PowerShell 5.1:
tests_windows/test_install_ps1_profile.py.
"""

from __future__ import annotations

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

