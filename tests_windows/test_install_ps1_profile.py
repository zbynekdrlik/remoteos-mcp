"""install.ps1's profile lookup in real Windows PowerShell 5.1 (#167): the desktop user's profile
folder comes from the account's SID (ProfileList), never from its name.

The functions are parsed out of the real file, as in test_install_ps1_key.py. The cases with a
folder named unlike its account give Get-RemoteOSProfilePath a ProfileList of their own under
HKCU (the runner cannot create a second signed-in account); one case reads the real HKLM key for
the runner's own account.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from test_install_ps1_key import _ps, _q


def _with_profile_list(tmp_path: Path, entries: str, call: str) -> dict:
    """Run `call` with $root = a fresh HKCU ProfileList holding `entries` (PowerShell, may use $root
    and $sid = the runner's SID); the key is removed afterwards."""
    root = f"HKCU:\\Software\\RemoteOSTest-{uuid.uuid4().hex}\\ProfileList"
    return _ps(tmp_path, f"""
$root = {_q(root)}
$sid = (Get-RemoteOSAccount $env:USERNAME).Value
New-Item -Path $root -Force | Out-Null
try {{
{entries}
    $r = {call}
    @{{ path = $r; isNull = ($null -eq $r) }} | ConvertTo-Json -Compress
}} finally {{
    Remove-Item -LiteralPath (Split-Path $root) -Recurse -Force
}}
""")


def test_a_folder_named_unlike_the_account_is_found_through_the_sid(tmp_path):
    # a REG_SZ with %VAR%: the provider does not expand it, so the function's own expansion is proven
    folder = tmp_path / "marketing.NOTEBOOK-7"
    folder.mkdir()
    out = _with_profile_list(tmp_path, f"""
    $env:REMOTEOS_TEST_PROFILES = {_q(tmp_path)}
    $key = New-Item -Path (Join-Path $root $sid) -Force
    New-ItemProperty -Path $key.PSPath -Name ProfileImagePath -PropertyType String `
        -Value '%REMOTEOS_TEST_PROFILES%\\marketing.NOTEBOOK-7' | Out-Null
""", "Get-RemoteOSProfilePath -User $env:USERNAME -ProfileListRoot $root")
    assert out["path"] == str(folder), out


def test_the_real_profile_list_gives_the_runner_s_own_profile(tmp_path):
    out = _ps(tmp_path, """
@{ path = (Get-RemoteOSProfilePath -User $env:USERNAME); home = $env:USERPROFILE } | ConvertTo-Json -Compress
""")
    assert out["path"] and out["path"].lower() == out["home"].lower(), out


def test_a_desktop_user_with_no_profile_entry_gets_none_never_the_runner_s(tmp_path):
    out = _with_profile_list(tmp_path, "", "Get-RemoteOSProfilePath -User $env:USERNAME -ProfileListRoot $root")
    assert out["isNull"] is True, out


def test_a_profile_entry_whose_folder_is_gone_gets_none(tmp_path):
    out = _with_profile_list(tmp_path, f"""
    $key = New-Item -Path (Join-Path $root $sid) -Force
    New-ItemProperty -Path $key.PSPath -Name ProfileImagePath -Value {_q(tmp_path / 'gone')} | Out-Null
""", "Get-RemoteOSProfilePath -User $env:USERNAME -ProfileListRoot $root")
    assert out["isNull"] is True, out


def test_another_account_with_no_profile_gets_none_never_the_runner_s(tmp_path):
    # a real local account that never signed in: the real HKLM ProfileList has no entry for its SID
    name = "rosmcp167" + uuid.uuid4().hex[:6]
    out = _ps(tmp_path, f"""
New-LocalUser -Name {_q(name)} -NoPassword | Out-Null
try {{
    $r = Get-RemoteOSProfilePath -User {_q(name)}
    @{{ isNull = ($null -eq $r); sid = (Get-RemoteOSAccount {_q(name)}).Value }} | ConvertTo-Json -Compress
}} finally {{
    Remove-LocalUser -Name {_q(name)}
}}
""")
    assert out["sid"].startswith("S-1-5-21-"), out
    assert out["isNull"] is True, out


def test_an_account_that_does_not_exist_gets_none(tmp_path):
    out = _ps(tmp_path, """
$r = Get-RemoteOSProfilePath -User 'remoteos-no-such-user-167'
@{ isNull = ($null -eq $r) } | ConvertTo-Json -Compress
""")
    assert out["isNull"] is True, out
