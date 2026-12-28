"""The shop PC skill's autologon.ps1 (#141) in Windows PowerShell 5.1.

Every mode runs for real on a disposable account that the test removes, with the runner's own
Winlogon values and LSA secret put back and compared. Each failing step runs against fakes of the
account calls and a registry key of the test's own, so nothing of the runner changes there.
"""

from __future__ import annotations

import os
import secrets
import time
import winreg

import pytest
from shop_pc_harness import (
    SKILL,
    WINLOGON,
    Account,
    LsaSecret,
    MutexHolder,
    b64,
    core,
    finish_piped,
    native_class,
    new_password,
    powershell,
    read_values,
    run_piped,
    start_piped,
    write_values,
)

# As set-autologon.sh sends it: the shared library, then the script
SCRIPT = "".join((SKILL / name).read_text(encoding="utf-8") for name in ("ssh-lib.ps1", "autologon.ps1"))
VALUES = ("AutoAdminLogon", "DefaultUserName", "DefaultDomainName", "DefaultPassword", "AutoLogonCount")


def _run(account: str, mode: str, current: str | None = None, new: str | None = None, **kwargs):
    lines = [account, mode, b64(current) if current else "-", b64(new) if new else "-", "END"]
    code, out, err = run_piped(kwargs.pop("script", SCRIPT), lines, **kwargs)
    for secret in (current, new):
        if secret:
            assert core(secret) not in out + err and b64(secret) not in out + err
    return code, out


# --- every mode, on a real disposable account ---------------------------------------------------


@pytest.fixture
def account():
    user = Account()
    try:
        yield user
    finally:
        user.remove()


@pytest.fixture
def machine():
    """The runner's Winlogon values and LSA secret: cleared for the test, then put back and compared."""
    lsa = LsaSecret()
    before, secret = read_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, VALUES), lsa.read()
    try:
        write_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, dict.fromkeys(VALUES))
        lsa.write(None)
        yield lsa
    finally:
        try:
            write_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, before)
        finally:
            lsa.write(secret)
    assert read_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, VALUES) == before and lsa.read() == secret


def _winlogon() -> dict:
    found = read_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, VALUES)
    return {name: value[0] if value else None for name, value in found.items()}


def _signin_is_on(account: Account, lsa: LsaSecret, password: str) -> None:
    assert _winlogon() == {"AutoAdminLogon": "1", "DefaultUserName": account.name, "DefaultDomainName": ".",
                           "DefaultPassword": None, "AutoLogonCount": None}
    assert lsa.read() == password.encode("utf-16-le")


def test_check_changes_nothing_and_reports_the_state(account, machine):
    code, out = _run(account.name, "check")
    assert code == 0 and out.rstrip().endswith("RESULT: OK check"), out
    for part in ("PasswordLastSet", "user may change password", "password expires", "maximum password age", "Winlogon"):
        assert part in out
    assert account.accepts(account.password) and machine.read() is None
    assert all(value is None for value in _winlogon().values())


def test_signin_stores_the_secret_and_no_readable_password(account, machine):
    write_values(winreg.HKEY_LOCAL_MACHINE, WINLOGON, {
        "DefaultPassword": ("stale", winreg.REG_SZ), "AutoLogonCount": (3, winreg.REG_DWORD)})
    code, out = _run(account.name, "signin", account.password)
    assert code == 0 and out.rstrip().endswith("RESULT: OK signin"), out
    _signin_is_on(account, machine, account.password)


@pytest.mark.parametrize("signin", [False, True])
def test_change(account, machine, signin):
    mode, new = "change-signin" if signin else "change", new_password()
    code, out = _run(account.name, mode, account.password, new)
    assert code == 0 and out.rstrip().endswith(f"RESULT: OK {mode}"), out
    assert "password changed" in out
    assert account.accepts(new) and not account.accepts(account.password)
    if signin:
        _signin_is_on(account, machine, new)
    else:
        assert machine.read() is None and _winlogon()["AutoAdminLogon"] is None


@pytest.mark.parametrize("signin", [False, True])
def test_change_unlock_works_although_windows_keeps_the_setting_lifted_for_an_administrator(account, machine, signin):
    account.lock_flag()
    mode, new = "change-unlock-signin" if signin else "change-unlock", new_password()
    code, out = _run(account.name, mode, account.password, new)
    assert code == 0 and out.rstrip().endswith(f"RESULT: OK {mode}"), out
    assert "NOTE" in out and "1322" in out and "now True" in out
    assert account.accepts(new) and account.may_change()
    if signin:
        _signin_is_on(account, machine, new)


@pytest.mark.parametrize("signin", [False, True])
def test_reset_needs_no_current_password_and_no_unlock(account, machine, signin):
    account.lock_flag()
    mode, new = "reset-signin" if signin else "reset", new_password()
    code, out = _run(account.name, mode, None, new)
    assert code == 0 and out.rstrip().endswith(f"RESULT: OK {mode}"), out
    assert account.accepts(new) and not account.may_change()
    if signin:
        _signin_is_on(account, machine, new)


@pytest.mark.parametrize("signin", [False, True])
def test_first_sets_a_password_on_an_account_that_has_none(account, machine, signin):
    account.clear_password()
    mode, new = "first-signin" if signin else "first", new_password()
    code, out = _run(account.name, mode, None, new)
    assert code == 0 and out.rstrip().endswith(f"RESULT: OK {mode}"), out
    assert "password changed" in out and account.accepts(new)
    if signin:
        _signin_is_on(account, machine, new)
    else:
        assert machine.read() is None and _winlogon()["AutoAdminLogon"] is None


def test_first_changes_nothing_on_an_account_that_has_a_password(account, machine):
    code, out = _run(account.name, "first-signin", None, new_password())
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED") and "no password (error 1326)" in out, out
    assert account.accepts(account.password) and machine.read() is None


def test_check_tells_whether_windows_accepts_the_stored_secret(account, machine):
    assert _run(account.name, "signin", account.password)[0] == 0
    code, out = _run(account.name, "check")
    assert code == 0 and "Windows accepts the stored sign-in secret" in out, out
    machine.write(new_password().encode("utf-16-le"))  # as after a change that ended before the store
    code, out = _run(account.name, "check")
    assert code == 1 and "do not restart" in out and out.rstrip().endswith("RESULT: FAILED"), out
    machine.write(None)
    code, out = _run(account.name, "check")
    assert code == 1 and "do not restart" in out, out


def test_the_list_of_other_enabled_administrators(account):
    source = native_class(SCRIPT, "ShopPcAccount")
    sids = powershell(f"$ErrorActionPreference='Stop'\n{source}\n[ShopPcAccount]::AdministratorSids() -join ' '")
    assert powershell(f"(Get-LocalUser {account.name}).SID.Value") in sids.split()


def test_a_wrong_current_password_changes_nothing(account, machine):
    code, out = _run(account.name, "change-signin", new_password(), new_password())
    assert code == 1 and "REFUSED" in out and "nothing was changed" in out
    assert out.rstrip().endswith("RESULT: REFUSED")
    assert account.accepts(account.password) and machine.read() is None


def test_a_locked_account_is_not_unlocked_without_the_mode(account, machine):
    account.lock_flag()
    code, out = _run(account.name, "change", account.password, new_password())
    assert code == 1 and "change-unlock" in out and out.rstrip().endswith("RESULT: REFUSED")
    assert account.accepts(account.password) and not account.may_change()


@pytest.mark.parametrize("mode", ["change", "reset", "first"])
def test_a_password_alone_is_not_changed_under_an_automatic_sign_in(account, machine, mode):
    assert _run(account.name, "signin", account.password)[0] == 0
    current = account.password if mode == "change" else None
    code, out = _run(account.name, mode, current, new_password())
    assert code == 1 and f"{mode}-signin" in out and out.rstrip().endswith("RESULT: REFUSED")
    _signin_is_on(account, machine, account.password)


def test_no_password_reaches_the_powershell_event_log(account, machine):
    """Module and script block logging on: no mode may leave the password in events 4103/4104.
    The control shows that ConvertTo-SecureString does."""
    policies = r"SOFTWARE\Policies\Microsoft\Windows\PowerShell"
    existed = powershell(f"Test-Path 'HKLM:\\{policies}'") == "True"
    assert not existed, "the runner already has a PowerShell policy: this test would overwrite it"
    new, changed = new_password(), new_password()
    control, marker = "Cc3!" + secrets.token_hex(8), "Dd4!" + secrets.token_hex(8)
    try:
        powershell(f"""$ErrorActionPreference='Stop'; $p = 'HKLM:\\{policies}'
New-Item "$p\\ModuleLogging\\ModuleNames" -Force | Out-Null; New-Item "$p\\ScriptBlockLogging" -Force | Out-Null
New-ItemProperty "$p\\ModuleLogging" EnableModuleLogging -Value 1 -PropertyType DWord | Out-Null
New-ItemProperty "$p\\ModuleLogging\\ModuleNames" '*' -Value '*' -PropertyType String | Out-Null
New-ItemProperty "$p\\ScriptBlockLogging" EnableScriptBlockLogging -Value 1 -PropertyType DWord | Out-Null""")
        powershell("ConvertTo-SecureString $env:CONTROL -AsPlainText -Force | Out-Null", CONTROL=control)
        code, out = _run(account.name, "reset-signin", None, new)
        assert code == 0, out
        code, out = _run(account.name, "change-signin", new, changed)
        assert code == 0, out
        powershell("ConvertTo-SecureString $env:MARKER -AsPlainText -Force | Out-Null", MARKER=marker)
    finally:
        powershell(f"$ErrorActionPreference='Stop'; Remove-Item 'HKLM:\\{policies}' -Recurse")
    found = powershell("""$ErrorActionPreference='Stop'
$filter = @{ LogName='Microsoft-Windows-PowerShell/Operational'; Id=4103,4104; StartTime=(Get-Date).AddMinutes(-10) }
for ($i = 0; $i -lt 30; $i++) {  # the marker was logged last: once it is there, the earlier events are too
    $text = (Get-WinEvent -FilterHashtable $filter | ForEach-Object { $_.Message }) -join ' '
    if ($text.Contains($env:MARKER)) { break }
    Start-Sleep 1
}
$leaks = @($env:SECRETS.Split(' ') | Where-Object { $text.Contains($_) }).Count
"$($text.Contains($env:MARKER)) $($text.Contains($env:CONTROL)) $leaks"
""", CONTROL=control, MARKER=marker,
                       SECRETS=" ".join([core(account.password), core(new), core(changed), b64(new), b64(changed)]))
    assert found == "True True 0"


# --- a failure at each step, against fakes -------------------------------------------------------

FAKES = """
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic;
public static class ShopPcAccount {
  public static Queue<int> Checks = new Queue<int>();
  public static int ChangeResult = 0, StoreResult = 0, MatchResult = 0, StoredResult = 0;
  public static string[] Admins = new string[] { "S-1-5-21-1-1" };
  public static string[] AdministratorSids() { return Admins; }
  public static int CheckStored(string u, string k) { return StoredResult; }
  public static bool ChangeThrows = false, StoreThrows = false;
  public static int Check(string u, string p) { return Checks.Count > 0 ? Checks.Dequeue() : 0; }
  public static int Change(string u, string o, string n) {
    if (ChangeThrows) throw new InvalidOperationException("change broke for " + n); return ChangeResult; }
  public static int Store(string k, string v) {
    if (StoreThrows) throw new InvalidOperationException("store broke"); return StoreResult; }
  public static int Matches(string k, string v) { return MatchResult; }
  public static long MaxPasswordAgeSeconds() { return 0xFFFFFFFFL; }
}
'@
$global:MayChange = $true
$global:Reads = 0
function Get-LocalUser { param($Name)
    $global:Reads++
    [pscustomobject]@{ Name = $Name; SID = 'S-1-5-21-1-1'; UserMayChangePassword = $global:MayChange
                       PasswordLastSet = [datetime]'2020-01-02 03:04:05'; PasswordExpires = $null } }
function Set-LocalUser { param($Name, $Password, $UserMayChangePassword)
    if ($null -ne $UserMayChangePassword) { $global:MayChange = $UserMayChangePassword } }
"""


class Faked:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.key))
        original = "HKLM:\\" + WINLOGON
        assert original in SCRIPT
        self.script = SCRIPT.replace(original, "HKCU:\\" + self.key)
        self.current, self.new = new_password(), new_password()

    def signin_on(self, user: str = "someone", domain: str = ".") -> None:
        write_values(winreg.HKEY_CURRENT_USER, self.key, {
            "AutoAdminLogon": ("1", winreg.REG_SZ), "DefaultUserName": (user, winreg.REG_SZ),
            "DefaultDomainName": (domain, winreg.REG_SZ)})

    def run(self, mode: str, prelude: str = "") -> tuple[int, str]:
        current = None if mode.startswith(("reset", "first")) else self.current
        new = None if mode == "signin" else self.new
        return _run("someone", mode, current, new, script=self.script, tmp_path=self.tmp, prelude=FAKES + prelude)

    def values(self) -> dict:
        return read_values(winreg.HKEY_CURRENT_USER, self.key, VALUES)


@pytest.fixture
def faked(tmp_path):
    case = Faked(tmp_path)
    try:
        yield case
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, case.key)


LOCKED = "$global:MayChange = $false\n"
THROW_ON_PASSWORD = "function Set-LocalUser { param($Name, $Password) throw 'policy said no' }\n"
THROW_ON_LIFT = ("function Set-LocalUser { param($Name, $Password, $UserMayChangePassword) "
                 "if ($UserMayChangePassword) { throw 'lift broke' } }\n")


def _put_back(error: str) -> str:
    return LOCKED + ("function Set-LocalUser { param($Name, $Password, $UserMayChangePassword) "
                     f"if ($UserMayChangePassword) {{ $global:MayChange = $true }} else {{ throw {error} }} }}\n")


# (mode, what breaks, then what the output must say)
FAILURES = [
    ("reset", THROW_ON_PASSWORD, ["stage: resetting the password", "password: UNKNOWN"]),
    ("reset-signin", "[ShopPcAccount]::Checks.Enqueue(1327)\n", ["was reset", "1327", "password: RESET"]),
    ("change-unlock", LOCKED + THROW_ON_LIFT, ["stage: lifting", "password: not changed"]),
    ("change", "[ShopPcAccount]::ChangeThrows = $true\n", ["stage: changing the password", "password: UNKNOWN"]),
    ("change", "[ShopPcAccount]::ChangeResult = 2245\n", ["2245", "password: not changed"]),
    ("change", "[ShopPcAccount]::ChangeResult = 1726\n0, 1326 | % { [ShopPcAccount]::Checks.Enqueue($_) }\n",
     ["1726", "password: UNKNOWN"]),
    ("first", "[ShopPcAccount]::ChangeResult = 2245\n1327, 1327 | % { [ShopPcAccount]::Checks.Enqueue($_) }\n",
     ["2245", "password: not changed"]),
    ("first", "[ShopPcAccount]::ChangeResult = 1726\n1327, 1326 | % { [ShopPcAccount]::Checks.Enqueue($_) }\n",
     ["1726", "password: UNKNOWN"]),
    ("change", "0, 1326 | % { [ShopPcAccount]::Checks.Enqueue($_) }\n",
     ["password changed", "1326", "password: CHANGED"]),
    ("signin", "[ShopPcAccount]::StoreThrows = $true\n", ["stage: storing the sign-in secret", "(LSA): UNKNOWN"]),
    ("signin", "[ShopPcAccount]::StoreResult = 5\n", ["error 5", "(LSA): UNKNOWN"]),
    ("signin", "[ShopPcAccount]::MatchResult = -1\n", ["stage: reading the sign-in secret back"]),
    ("signin", "function New-ItemProperty { throw 'registry broke' }\n",
     ["stage: writing Winlogon", "(LSA): stored and read back"]),
    ("change-signin", "[ShopPcAccount]::StoreResult = 5\n", ["password changed", "password: CHANGED"]),
    ("change-unlock", _put_back("'something else'"), ["password changed", "could not be put back", "now True"]),
    ("change", "function Get-LocalUser { if ($global:Reads++ -gt 0) { throw 'read broke' } "
               "[pscustomobject]@{ UserMayChangePassword = $true } }\n",
     ["password changed", "password: CHANGED", "could not be read"]),
]


@pytest.mark.parametrize(("mode", "breaks", "says"), FAILURES)
def test_a_failing_step_names_its_stage_and_the_state(faked, mode, breaks, says):
    code, out = faked.run(mode, breaks)
    assert code == 1 and out.rstrip().endswith("RESULT: FAILED"), out
    for text in says:
        assert text in out, out
    assert "nothing was changed" not in out


def test_add_type_failing_changes_nothing(faked):
    code, out = _run("someone", "signin", faked.current, script=faked.script, tmp_path=faked.tmp,
                     prelude="function Add-Type { throw 'no compiler' }\n")
    assert code == 1 and "stage: loading the Windows functions" in out and "password: not changed" in out
    assert all(value is None for value in faked.values().values())


@pytest.mark.parametrize("error", [
    "(New-Object ComponentModel.Win32Exception 1322)", "(New-Object InvalidOperationException 'last administrator')"])
def test_the_last_administrator_error_is_tolerated_with_a_note(faked, error):
    code, out = faked.run("change-unlock", _put_back(error))
    assert code == 0 and out.rstrip().endswith("RESULT: OK change-unlock"), out
    assert "NOTE" in out and "1322" in out and "now True" in out


@pytest.mark.parametrize("error", [
    "(New-Object InvalidOperationException 'cannot for this user')", "(New-Object Exception 'account x-1322 failed')"])
def test_an_unnumbered_error_is_not_tolerated_for_an_account_that_is_no_administrator(faked, error):
    code, out = faked.run("change-unlock", "[ShopPcAccount]::Admins = 'S-1-5-21-1-2'\n" + _put_back(error))
    assert code == 1 and "could not be put back" in out and "NOTE" not in out, out


def test_a_number_in_an_error_text_is_not_the_error_code(faked):
    code, out = faked.run("change-unlock", _put_back("(New-Object Exception 'account x-1322 failed')"))
    assert code == 1 and "could not be put back" in out and "NOTE" not in out, out


def test_the_last_administrator_error_is_tolerated_although_another_one_is_enabled(faked):
    both = "[ShopPcAccount]::Admins = 'S-1-5-21-1-1', 'S-1-5-21-1-2'\n"
    code, out = faked.run("change-unlock", both + _put_back("(New-Object InvalidOperationException 'last')"))
    assert code == 0 and "NOTE" in out and out.rstrip().endswith("RESULT: OK change-unlock"), out


def test_the_setting_is_put_back_when_the_change_throws(faked):
    code, out = faked.run("change-unlock", LOCKED + "[ShopPcAccount]::ChangeThrows = $true\n")
    assert code == 1 and "stage: changing the password" in out and "now False" in out


def test_a_failure_after_the_change_warns_about_the_old_secret(faked):
    faked.signin_on()
    code, out = faked.run("change-signin", "0, 1327 | % { [ShopPcAccount]::Checks.Enqueue($_) }\n"
                          "[ShopPcAccount]::StoredResult = 1326\n")
    assert code == 1 and "still ON" in out and "OLD secret" in out and "do not restart" in out
    assert "was not set" not in out


def test_no_false_warning_when_windows_still_accepts_the_stored_secret(faked):
    faked.signin_on()
    code, out = faked.run("change-signin", "[ShopPcAccount]::ChangeResult = 2245\n")
    assert code == 1 and "WARNING" not in out, out


@pytest.mark.parametrize("result", [1326, -1, -5])
def test_a_refused_rerun_and_check_warn_about_a_secret_that_is_not_accepted(faked, result):
    faked.signin_on()
    stored = f"[ShopPcAccount]::StoredResult = {result}\n"
    code, out = faked.run("change-signin", "[ShopPcAccount]::Checks.Enqueue(1326)\n" + stored)
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED") and "do not restart" in out, out
    code, out, _ = run_piped(faked.script, ["someone", "check", "-", "-", "END"], faked.tmp, FAKES + stored)
    assert code == 1 and out.rstrip().endswith("RESULT: FAILED") and "do not restart" in out, out
    _check_claims_nothing_about_before(out)


@pytest.mark.parametrize("user", ["someone", "other"])
def test_an_unfinished_sign_in_always_says_not_to_restart(faked, user):
    faked.signin_on(user)
    code, out = faked.run("signin", "function New-ItemProperty { throw 'registry broke' }\n")
    assert code == 1 and "(LSA): stored and read back" in out and "do not restart" in out, out


def test_a_readable_password_with_the_sign_in_on_is_a_warning(faked):
    faked.signin_on()
    write_values(winreg.HKEY_CURRENT_USER, faked.key, {"DefaultPassword": ("x", winreg.REG_SZ)})
    _, out, _ = run_piped(faked.script, ["someone", "check", "-", "-", "END"], faked.tmp, FAKES)
    assert "WARNING" in out and "readable" in out


@pytest.mark.parametrize("user", [".\\someone", "{computer}\\someone", "\\SOMEONE"])
def test_a_qualified_user_name_is_the_same_account(faked, user):
    faked.signin_on(user.format(computer=os.environ["COMPUTERNAME"]))
    code, out = faked.run("change")
    assert code == 1 and "change-signin" in out and out.rstrip().endswith("RESULT: REFUSED"), out


@pytest.mark.parametrize("mode", ["change", "change-unlock", "reset"])
@pytest.mark.parametrize("where", ["domain", "user"])
def test_a_sign_in_under_an_old_computer_name_blocks_a_password_alone(faked, mode, where):
    old = "OLD" + secrets.token_hex(4).upper()
    if where == "domain":
        faked.signin_on("someone", old)
    else:
        faked.signin_on(old + "\\someone")
    before = faked.values()
    code, out = faked.run(mode, "function Set-LocalUser { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED") and "RAN" not in out, out
    assert "may be on" in out and f"{mode}-signin" in out and "do not restart" in out
    assert faked.values() == before


def test_check_never_ends_ok_under_an_old_computer_name(faked):
    faked.signin_on("someone", "OLD" + secrets.token_hex(4).upper())
    code, out, _ = run_piped(faked.script, ["someone", "check", "-", "-", "END"], faked.tmp, FAKES)
    assert code == 1 and "may be on" in out and "do not restart" in out, out
    assert "confirm with the owner" in out and out.rstrip().endswith("RESULT: FAILED")


def test_a_signin_mode_repairs_an_old_computer_name(faked):
    faked.signin_on("someone", "OLD" + secrets.token_hex(4).upper())
    code, out = faked.run("change-signin")
    assert code == 0 and "may be on" not in out, out
    assert faked.values()["DefaultDomainName"] == (".", winreg.REG_SZ)


def test_an_unresolved_upn_may_be_this_account(faked):
    faked.signin_on("someone@old.example.invalid", "")
    code, out = faked.run("change")
    assert code == 1 and "may be on" in out and out.rstrip().endswith("RESULT: REFUSED"), out
    assert "confirm with the owner" in out


@pytest.mark.parametrize("user", ["other", "OLDDOMAIN\\other", "other@old.example.invalid"])
def test_another_domain_account_does_not_block(faked, user):
    faked.signin_on(user, "OLDDOMAIN")
    code, out = faked.run("change")
    assert code == 0 and "may be on" not in out, out


def test_a_lookup_is_reused_while_winlogon_is_the_same(faked):
    """A lookup that works at the start and fails at the end must not turn a done change into a failure."""
    faked.signin_on("someone", "OTHERDOMAIN")
    code, out = faked.run("change", """
$global:Lookups = 0
function New-Object { param([Parameter(Position = 0)]$TypeName, [Parameter(Position = 1)][object[]]$ArgumentList)
    if ($TypeName -eq 'Security.Principal.NTAccount') {
        $one = [pscustomobject]@{}
        $one | Add-Member ScriptMethod Translate {
            if ($global:Lookups++) { throw 'the domain does not answer now' }
            [pscustomobject]@{ Value = 'S-1-5-21-9-9' } }
        return $one
    }
    if ($null -eq $ArgumentList) { return Microsoft.PowerShell.Utility\\New-Object $TypeName }
    Microsoft.PowerShell.Utility\\New-Object $TypeName $ArgumentList
}
""")
    assert code == 0 and "password changed" in out and "may be on" not in out, out
    assert out.rstrip().endswith("RESULT: OK change")


def test_a_domain_that_resolves_to_another_account_does_not_block(faked):
    faked.signin_on("SYSTEM", "NT AUTHORITY")  # a real authority: another SID than the local account's
    code, out = _run("SYSTEM", "change", faked.current, faked.new, script=faked.script, tmp_path=faked.tmp,
                     prelude=FAKES)
    assert code == 0 and "may be on" not in out and "do not restart" not in out, out


# --- one run at a time ---------------------------------------------------------------------------

ALL_MODES = ["check", "signin", "change", "change-signin", "change-unlock", "change-unlock-signin", "reset",
             "reset-signin", "first", "first-signin"]


def _lines(mode: str) -> list[str]:
    current = "-" if mode == "check" or mode.startswith(("reset", "first")) else b64(new_password())
    return ["someone", mode, current, "-" if mode in ("check", "signin") else b64(new_password()), "END"]


def _says_another_run_is_active(code: int, out: str) -> None:
    assert code == 1 and "another run is active" in out and out.rstrip().endswith("RESULT: REFUSED"), out
    assert "RESULT: OK" not in out
    # What the other run does is not known: nothing may be called unchanged, and nothing is read half way
    assert "nothing was changed" not in out and "not changed by this run" not in out
    assert "this run changed nothing" in out and "STATE password: UNKNOWN" in out and "do not restart" in out
    assert "PasswordLastSet: now" not in out and "AutoAdminLogon=" not in out


@pytest.mark.parametrize("mode", ALL_MODES)
def test_no_mode_runs_while_another_run_holds_the_lock(faked, mode):
    touched = FAKES + "function Get-LocalUser { [Console]::Out.WriteLine('TOUCHED') }\n"
    with MutexHolder(owned=True):
        code, out, _ = run_piped(faked.script, _lines(mode), faked.tmp, touched)
    _says_another_run_is_active(code, out)
    assert "TOUCHED" not in out
    assert all(value is None for value in faked.values().values())


def _paused(faked, name: str) -> tuple[str, object, object]:
    """A prelude whose run stops at its first account read (after it took the lock) until go() is called."""
    started, go = faked.tmp / f"{name}.started", faked.tmp / f"{name}.go"
    prelude = FAKES + f"""
function Get-LocalUser {{ param($Name)
    if (-not [IO.File]::Exists('{started}')) {{
        [IO.File]::WriteAllText('{started}', 'x')
        for ($i = 0; $i -lt 1200 -and -not [IO.File]::Exists('{go}'); $i++) {{ [Threading.Thread]::Sleep(50) }}
    }}
    [pscustomobject]@{{ Name = $Name; SID = 'S-1-5-21-1-1'; UserMayChangePassword = $true
                       PasswordLastSet = [datetime]'2020-01-02'; PasswordExpires = $null }} }}
"""
    return prelude, started, go


def _wait_for(path) -> None:
    deadline = time.monotonic() + 60
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never came"
        time.sleep(0.05)


def test_a_check_during_a_change_is_refused_and_one_after_it_is_ok(faked):
    prelude, started, go = _paused(faked, "first")
    first = start_piped(faked.script, _lines("change"), faked.tmp, prelude)
    try:
        _wait_for(started)
        code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, FAKES)
        _says_another_run_is_active(code, out)
        go.write_text("x")
        code, out, _ = finish_piped(first)
    finally:
        first.kill()
    assert code == 0 and "password changed" in out and out.rstrip().endswith("RESULT: OK change"), out
    code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, FAKES)
    assert code == 0 and out.rstrip().endswith("RESULT: OK check"), out


CHANGED = FAKES + """
function Get-LocalUser { param($Name)
    [pscustomobject]@{ Name = $Name; SID = 'S-1-5-21-1-1'; UserMayChangePassword = $true
                       PasswordLastSet = [datetime]'2024-05-06 07:08:09'; PasswordExpires = $null } }
"""


def _check_claims_nothing_about_before(out: str) -> None:
    [line] = [line for line in out.splitlines() if "PasswordLastSet" in line and line.startswith("STATE")]
    assert line.startswith("STATE PasswordLastSet: now ") and "before" not in line and "start" not in line
    assert "not changed" not in out and "nothing was changed" not in out
    assert "recorded" in out and "UNKNOWN" in out


def test_a_check_never_says_whether_the_password_was_changed(faked):
    code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, FAKES)
    assert code == 0, out
    _check_claims_nothing_about_before(out)


def test_after_a_killed_run_there_is_no_note_and_no_claim_about_the_password(faked):
    prelude, started, _ = _paused(faked, "killed")
    first = start_piped(faked.script, _lines("change"), faked.tmp, prelude)
    try:
        _wait_for(started)
    finally:
        first.kill()
        first.communicate(timeout=60)
    # Nobody else has the lock open, so Windows removed it with the killed run: nothing tells this check about it
    code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, CHANGED)
    assert code == 0 and "NOTE" not in out and out.rstrip().endswith("RESULT: OK check"), out
    assert "STATE PasswordLastSet: now 2024-05-06 07:08:09" in out
    _check_claims_nothing_about_before(out)


def test_a_change_calls_its_own_first_read_the_start_of_this_run(faked):
    code, out = faked.run("change")
    assert code == 0 and "(at the start of this run: 2020-01-02 03:04:05)" in out and "(before:" not in out, out


def test_an_abandoned_lock_is_taken_over_with_a_note_and_the_state_is_read_again(faked):
    prelude, started, _ = _paused(faked, "killed")
    with MutexHolder():  # the rare case: a third process still has the lock open
        first = start_piped(faked.script, _lines("change"), faked.tmp, prelude)
        try:
            _wait_for(started)
        finally:
            first.kill()
            first.communicate(timeout=60)
        code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, FAKES)
    assert code == 0 and "NOTE" in out and "ended without releasing the lock" in out, out
    assert "recorded" in out
    assert "PasswordLastSet: now" in out and out.rstrip().endswith("RESULT: OK check")


@pytest.mark.parametrize(("lines", "prelude", "end"), [
    (["someone", "check", "-", "-", "END"], "", "RESULT: OK check"),
    (["someone", "check"], "", "RESULT: REFUSED"),
    (["someone", "check", "-", "-", "END"], "function Get-LocalUser { throw 'broke' }\n", "RESULT: FAILED"),
])
def test_the_lock_is_released_at_every_end(faked, lines, prelude, end):
    with MutexHolder():  # a lock that was only dropped by the exit would be "abandoned" for the next run
        code, out, _ = run_piped(faked.script, lines, faked.tmp, FAKES + prelude)
        assert out.rstrip().endswith(end), out
        code, out, _ = run_piped(faked.script, _lines("check"), faked.tmp, FAKES)
    assert code == 0 and "without releasing" not in out and "NOTE" not in out, out


@pytest.mark.parametrize("sddl", [
    "O:BAD:P(A;;0x1f0001;;;SY)(A;;0x1f0001;;;BA)(A;;0x1f0001;;;WD)",  # anyone could hold or release it
    "O:BAD:P(A;;0x1f0001;;;SY)(A;;0x1f0001;;;BA)(A;;0x40000;;;BU)",  # Users could give themselves any right
])
def test_a_lock_that_somebody_else_could_control_is_refused(faked, sddl):
    with MutexHolder(sddl):
        code, out, _ = run_piped(faked.script, _lines("change"), faked.tmp, FAKES)
    assert code == 1 and "lock" in out and "this run changed nothing" in out, out
    assert "password changed" not in out and out.rstrip().endswith("RESULT: REFUSED")


def test_a_lock_that_another_account_owns_is_refused(faked):
    # Only Administrators and SYSTEM have rights, but the owner could give itself any right
    owner = powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    with MutexHolder(f"O:{owner}D:P(A;;0x1f0001;;;SY)(A;;0x1f0001;;;BA)"):
        code, out, _ = run_piped(faked.script, _lines("change"), faked.tmp, FAKES)
    assert code == 1 and "its owner is another account" in out and "this run changed nothing" in out, out
    assert "password changed" not in out and out.rstrip().endswith("RESULT: REFUSED")


def test_another_account_s_sign_in_is_not_called_stale(faked):
    faked.signin_on("other")
    code, out = faked.run("change")
    assert code == 0 and "OLD secret" not in out, out


@pytest.mark.parametrize("name", ["DefaultPassword", "AutoLogonCount"])
def test_a_value_that_cannot_be_removed_is_a_failure(faked, name):
    write_values(winreg.HKEY_CURRENT_USER, faked.key, {name: ("1", winreg.REG_SZ)})
    for remove in ("throw 'denied'", ""):  # an error, then a removal that silently does nothing
        code, out = faked.run("signin", f"function Remove-ItemProperty {{ {remove} }}\n")
        assert code == 1 and out.rstrip().endswith("RESULT: FAILED") and name in out, out


def test_a_winlogon_value_that_did_not_stick_is_a_failure(faked):
    code, out = faked.run("signin", """function New-ItemProperty { param([Parameter(Position=0)]$LiteralPath, $Name,
    $Value, $PropertyType, [switch]$Force)
    if ($Name -ne 'DefaultUserName') {
        Microsoft.PowerShell.Management\\New-ItemProperty $LiteralPath -Name $Name -Value $Value `
            -PropertyType $PropertyType -Force } }
""")
    assert code == 1 and "DefaultUserName" in out and out.rstrip().endswith("RESULT: FAILED"), out


@pytest.mark.parametrize("lines", [
    ["someone", "change", "QQ==", "Qg=="],  # no END: a cut transfer must never set half a password
    ["someone", "change", "QQ==", "Qg"], ["someone", "change", "not base64!", "Qg==", "END"],
    ["someone", "change", "QQ==", "-", "END"], ["someone", "change", "-", "Qg==", "END"],
    ["someone", "reset", "QQ==", "Qg==", "END"], ["someone", "signin", "QQ==", "Qg==", "END"],
    ["someone", "check", "QQ==", "-", "END"], ["someone", "unlock", "QQ==", "Qg==", "END"],
    ["some'one", "check", "-", "-", "END"], ["someone", "change", "QQ==", "/w==", "END"],
    ["someone", "reset", "-", "QQo=", "END"], ["someone", "first", "QQ==", "Qg==", "END"],
    ["someone", "first", "-", "-", "END"], [],
])
def test_bad_input_is_refused_with_nothing_changed(faked, lines):
    code, out, _ = run_piped(faked.script, lines, faked.tmp, FAKES)
    assert code == 1 and "nothing was changed" in out and out.rstrip().endswith("RESULT: REFUSED"), out
    assert all(value is None for value in faked.values().values())


def test_an_error_text_never_shows_a_password(faked):
    faked.new = "Ee5!" + secrets.token_hex(8)  # ASCII: the output's code page cannot hide a leak
    code, out = faked.run("change", "[ShopPcAccount]::ChangeThrows = $true\n")  # its message holds the new password
    assert code == 1 and "change broke" in out and faked.new not in out


def test_the_expiry_is_reported_as_a_warning(faked):
    code, out = faked.run("signin", """function Get-LocalUser { [pscustomobject]@{ UserMayChangePassword = $true
    PasswordLastSet = Get-Date; PasswordExpires = (Get-Date).AddDays(42) } }
""")
    assert code == 0 and "WARNING" in out and "expires" in out, out


def test_the_script_is_ascii():
    assert SCRIPT.isascii()  # Windows PowerShell 5.1 reads a BOM-less file in the ANSI page
