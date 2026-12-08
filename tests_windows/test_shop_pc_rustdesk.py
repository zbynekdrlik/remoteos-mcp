"""The shop PC skill's rustdesk.ps1 (#141) in Windows PowerShell 5.1.

RustDesk is never installed here. Its exe is a small compiled stand-in with RustDesk's file version
that records the arguments it got and answers like `rustdesk.exe --password` (RustDesk 1.3.8,
core_main.rs: "Done!" after the IPC call). The service, the audit policy and the sensor are a
registry key of the test's own and fakes, so nothing of the runner changes. The argument quoting,
the process start and the real audit query run for real.
"""

from __future__ import annotations

import base64
import secrets
import subprocess
import time
import winreg
from contextlib import contextmanager
from pathlib import Path

import pytest
from shop_pc_harness import (
    SKILL,
    MutexHolder,
    b64,
    core,
    finish_piped,
    powershell,
    q,
    redirect,
    run_piped,
    start_piped,
)

SCRIPT = "".join((SKILL / name).read_text(encoding="utf-8") for name in ("ssh-lib.ps1", "rustdesk.ps1"))

FAKE_EXE = r"""
using System; using System.IO; using System.Text; using System.Threading; using System.Reflection;
[assembly: AssemblyFileVersion("VERSION")]
public static class FakeRustDesk {
  public static int Main(string[] args) {
    StringBuilder seen = new StringBuilder();
    foreach (string a in args) { seen.AppendLine(Convert.ToBase64String(Encoding.UTF8.GetBytes(a))); }
    File.WriteAllText(Environment.GetEnvironmentVariable("FAKE_RD_ARGS"), seen.ToString());
    string mode = Environment.GetEnvironmentVariable("FAKE_RD_MODE");
    string config = Environment.GetEnvironmentVariable("FAKE_RD_CONFIG");
    string mine = Environment.GetEnvironmentVariable("FAKE_RD_USERCONFIG");
    if (Environment.GetEnvironmentVariable("RUST_LOG") != "off") {  // RustDesk logs its arguments at debug level
      string log = Environment.GetEnvironmentVariable("FAKE_RD_LOG");
      Directory.CreateDirectory(log);
      string debug = args.Length > 1 ? args[1].Replace("\\", "\\\\").Replace("\"", "\\\"") : "";
      File.WriteAllText(Path.Combine(log, "rustdesk_rCURRENT.log"),
        "main start args: [\"--password\", \"" + debug + "\"]\n");
    }
    if (mode == "sleep") { Thread.Sleep(30000); return 0; }
    if (mode == "refuse") { Console.WriteLine("Installation and administrative privileges required!"); return 0; }
    if (mode == "leak") { Console.WriteLine("bad value " + args[1]); return 0; }
    // The CLI stores the text in its own config first, then the server in the service's (unless it is equal)
    string text = "enc_id = 'x'\npassword = '00" + Convert.ToBase64String(Encoding.UTF8.GetBytes(args[1]))
      + "'\nsalt = 'y'\n\n[socks]\npassword = 'other'\n";
    if (mode == "store" || mode == "done") { File.WriteAllText(mine, text); }
    if (mode == "store") { File.WriteAllText(config, text); }
    Console.WriteLine("Done!");
    return 0;
  }
}
"""

FAKES = """
Add-Type -TypeDefinition @'
public static class ShopPcAudit {
  public static long Flags = 0, User = 0;
  public static long ProcessCreation() { return Flags; }
  public static long PerUser() { return User; }
}
'@
$global:RustDeskStatus = 'Running'
$global:SenseStatus = 'Stopped'
function Get-Service { [CmdletBinding()] param($Name)
    if ($Name -eq 'Sense') { return [pscustomobject]@{ Name = $Name; Status = $global:SenseStatus } }
    [pscustomobject]@{ Name = $Name; Status = $global:RustDeskStatus; StartType = 'Automatic' } }
"""


INITIAL = "enc_id = 'x'\nsalt = 'y'\n"


DENY = r"""param($Path, [switch]$Undo)
$ErrorActionPreference = 'Stop'
$rights = [Security.AccessControl.RegistryRights]'ChangePermissions, ReadPermissions'
# ReadWriteSubTree: without it .NET's SetAccessControl refuses a key that was not opened as writable
$check = [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree
$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($Path, $check, $rights)
$acl = $key.GetAccessControl()
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$rule = New-Object Security.AccessControl.RegistryAccessRule($me, 'QueryValues', 'Deny')
if ($Undo) { [void]$acl.RemoveAccessRule($rule) } else { $acl.AddAccessRule($rule) }
$key.SetAccessControl($acl)
$key.Close()
"""


@contextmanager
def denied(tmp_path: Path, key: str):
    """The current user may not read *key* (below HKCU), until the block ends."""
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, key))
    script = tmp_path / f"deny-{secrets.token_hex(4)}.ps1"
    script.write_text(DENY, encoding="utf-8")
    run = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Path", key]
    done = subprocess.run(run, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    try:
        yield
    finally:
        done = subprocess.run([*run, "-Undo"], capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stdout + done.stderr


class RustDeskMutex(MutexHolder):
    NAME = r"Global\remoteos-shop-pc-rustdesk"


def _build_exe(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    source = FAKE_EXE.replace("VERSION", version)
    powershell("$ErrorActionPreference='Stop'; Add-Type -TypeDefinition $env:SOURCE -OutputType ConsoleApplication "
               f"-OutputAssembly {q(path)}", SOURCE=source)


class Box:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.exe = tmp_path / "Program Files" / "RustDesk" / "rustdesk.exe"
        self.config = tmp_path / "RustDesk.toml"
        self.args = tmp_path / "args.txt"
        self.user_config = tmp_path / "user" / "RustDesk.toml"
        self.user_config.parent.mkdir()
        self.log = tmp_path / "log"
        _build_exe(self.exe, "1.3.8.0")
        self.config.write_text(INITIAL)  # what RustDesk writes at its first start, without a permanent password
        script = SCRIPT
        for original, replaced in (
            ("$Exe = Join-Path $env:ProgramFiles 'RustDesk\\rustdesk.exe'", f"$Exe = {q(self.exe)}"),
            ("$Config = Join-Path $env:SystemRoot 'ServiceProfiles\\LocalService\\AppData\\Roaming\\RustDesk\\config"
             "\\RustDesk.toml'", f"$Config = {q(self.config)}"),
            ("$StoreLimitS = 15", "$StoreLimitS = 2"),
            ("$UserConfig = Join-Path $Roaming 'RustDesk\\config\\RustDesk.toml'",
             f"$UserConfig = {q(self.user_config)}"),
            ("$LogDir = Join-Path $Roaming 'RustDesk\\log\\password'", f"$LogDir = {q(self.log)}"),
        ):
            assert original in script, original
            script = script.replace(original, replaced)
        self.script = redirect(script, "HKCU:\\" + self.key)
        self.services = self.key + r"\HKLM\SYSTEM\CurrentControlSet\Services"
        self.audit = self.key + r"\HKLM\Software\Microsoft\Windows\CurrentVersion\Policies\System\Audit"
        self.service(f'"{self.exe}" --service')
        monkeypatch.setenv("FAKE_RD_ARGS", str(self.args))
        monkeypatch.setenv("FAKE_RD_CONFIG", str(self.config))
        monkeypatch.setenv("FAKE_RD_USERCONFIG", str(self.user_config))
        monkeypatch.setenv("FAKE_RD_LOG", str(self.log))
        monkeypatch.setenv("FAKE_RD_MODE", "store")
        self.monkeypatch = monkeypatch

    def service(self, image: str) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.services + r"\RustDesk") as handle:
            winreg.SetValueEx(handle, "ImagePath", 0, winreg.REG_EXPAND_SZ, image)

    def policy(self, value: int) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.audit) as handle:
            winreg.SetValueEx(handle, "ProcessCreationIncludeCmdLine_Enabled", 0, winreg.REG_DWORD, value)

    def answers(self, mode: str) -> None:
        self.monkeypatch.setenv("FAKE_RD_MODE", mode)

    def run(self, mode: str, password: str | None = None, prelude: str = "", script: str | None = None,
            lines: list[str] | None = None) -> tuple[int, str]:
        lines = lines or ["someone", mode, "-", b64(password) if password else "-", "END"]
        code, out, err = run_piped(script or self.script, lines, self.tmp, FAKES + prelude)
        if password:
            assert core(password) not in out + err and b64(password) not in out + err
        return code, out + err

    @property
    def got(self) -> list[str] | None:
        if not self.args.exists():
            return None
        return [base64.b64decode(line).decode() for line in self.args.read_text().split()]

    def stored(self) -> str:
        return self.config.read_text()


@pytest.fixture
def box(tmp_path, monkeypatch):
    case = Box(tmp_path, monkeypatch)
    try:
        yield case
    finally:
        subprocess.run(["reg", "delete", "HKCU\\" + case.key, "/f"], capture_output=True, check=False)


PASSWORDS = ['Aa1! "q" \\x\\ ž ' + secrets.token_hex(8), "trailing\\" + secrets.token_hex(8) + "\\",
             'quote\\"' + secrets.token_hex(8), "plain" + secrets.token_hex(8)]


@pytest.mark.parametrize("password", PASSWORDS)
def test_rustdesk_gets_exactly_one_argument_with_the_password_and_the_config_is_read_back(box, password):
    code, out = box.run("rustdesk", password)
    assert code == 0 and out.rstrip().endswith("RESULT: OK rustdesk"), out
    assert box.got == ["--password", password]
    assert "set, read back: the service config changed in this run" in out
    assert "STATE permanent password: set (at the start of this run: not set)" in out
    assert "STATE RustDesk service: Running" in out and "rustdesk.exe: Done!" in out
    assert not box.log.exists() or all(f.stat().st_size == 0 for f in box.log.iterdir())


def test_a_password_in_rustdesk_log_fails_and_is_not_printed(box):
    """The control: without RUST_LOG=off the stand-in logs its arguments, as RustDesk 1.3.8 does."""
    original = 'i.EnvironmentVariables["RUST_LOG"] = "off";'
    assert original in box.script
    code, out = box.run("rustdesk", PASSWORDS[0], script=box.script.replace(original, ""))
    assert code == 1 and "RustDesk wrote to its --password log folder during this run" in out, out
    assert "rustdesk_rCURRENT.log" in out and out.rstrip().endswith("RESULT: FAILED")


@pytest.mark.parametrize("mode", ["rustdesk-check", "rustdesk"])
def test_old_non_empty_logs_refuse_before_anything_runs(box, mode):
    box.log.mkdir()
    (box.log / "rustdesk_r2025.log").write_text("something")
    (box.log / "empty.log").write_text("")
    code, out = box.run(mode, PASSWORDS[3] if mode == "rustdesk" else None)
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED") and box.got is None, out
    assert "1 non-empty file(s) from an earlier run: rustdesk_r2025.log" in out and "empty.log" not in out


def test_empty_old_logs_are_fine(box):
    box.log.mkdir()
    (box.log / "rustdesk_rCURRENT.log").write_text("")
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 0, out


def test_check_reads_only_and_ends_ok_when_rustdesk_may_run(box):
    code, out = box.run("rustdesk-check")
    assert code == 0 and out.rstrip().endswith("RESULT: OK rustdesk-check"), out
    assert box.got is None and box.stored() == INITIAL
    assert "STATE rustdesk.exe: version 1.3.8" in out
    assert "STATE policy ProcessCreationIncludeCmdLine_Enabled: not set" in out
    assert "STATE audit process creation: no Success (flags 0, this account's own 0)" in out
    assert "STATE permanent password: not set" in out


def test_check_fails_without_the_service_config(box):
    box.config.unlink()
    code, out = box.run("rustdesk-check")
    assert code == 1 and "STATE service config: absent" in out and out.rstrip().endswith("RESULT: FAILED"), out


@pytest.mark.parametrize(("policy", "flags", "allowed"), [
    (None, 1, True),  # the policy is not set: no command line in the event
    (0, 3, True),
    (1, 0, True),  # no process creation event at all
    (1, 2, True),  # Failure only
    (1, 1, False),
    (1, 3, False),
    (1, -5, False),  # the audit query failed
    (0, -5, True),
    (1, "0; [ShopPcAudit]::User = 1", False),  # Success for this account alone
    (1, "0; [ShopPcAudit]::User = -5", False),  # its per-user policy could not be read
    (0, "1; [ShopPcAudit]::User = 1", True),
])
def test_the_password_is_sent_only_when_command_lines_are_not_recorded(box, policy, flags, allowed):
    if policy is not None:
        box.policy(policy)
    code, out = box.run("rustdesk", PASSWORDS[3], f"[ShopPcAudit]::Flags = {flags}\n")
    if allowed:
        assert code == 0 and box.got == ["--password", PASSWORDS[3]], out
    else:
        assert code == 1 and out.rstrip().endswith("RESULT: REFUSED"), out
        assert "process creation events may hold command lines" in out and "nothing was changed" in out
        assert box.got is None and box.stored() == INITIAL


def test_the_policy_that_cannot_be_read_needs_the_audit_off(box):
    box.policy(0)
    broken = ("function Get-ItemProperty { param($LiteralPath) if ($LiteralPath -like '*Audit') { throw 'denied' } "
              "Microsoft.PowerShell.Management\\Get-ItemProperty -LiteralPath $LiteralPath }\n")
    code, out = box.run("rustdesk", PASSWORDS[3], broken + "[ShopPcAudit]::Flags = 1\n")
    assert code == 1 and "ProcessCreationIncludeCmdLine_Enabled: UNKNOWN" in out and box.got is None, out
    code, out = box.run("rustdesk", PASSWORDS[3], broken)
    assert code == 0 and box.got == ["--password", PASSWORDS[3]], out


def test_an_audit_policy_key_that_cannot_be_read_needs_the_audit_off(box):
    with denied(box.tmp, box.audit):
        code, out = box.run("rustdesk", PASSWORDS[3], "[ShopPcAudit]::Flags = 1\n")
    assert code == 1 and "ProcessCreationIncludeCmdLine_Enabled: UNKNOWN" in out and box.got is None, out


def test_a_sysmon_key_that_cannot_be_read_refuses(box):
    with denied(box.tmp, box.services + r"\SysmonDrv"):
        code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and "whether Sysmon is installed could not be read" in out and box.got is None, out


@pytest.mark.parametrize("name", ["SysmonDrv", "Sysmon", "Sysmon64"])
def test_sysmon_refuses(box, name):
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, box.services + "\\" + name))
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and "Sysmon is installed" in out and box.got is None, out


def test_a_running_endpoint_sensor_refuses_and_a_stopped_one_does_not(box):
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, box.services + r"\Sense"))
    code, out = box.run("rustdesk", PASSWORDS[3], "$global:SenseStatus = 'Running'\n")
    assert code == 1 and "Defender for Endpoint sensor runs" in out and box.got is None, out
    code, out = box.run("rustdesk-check", None, "$global:SenseStatus = 'Running'\n")
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED"), out
    code, out = box.run("rustdesk-check")
    assert code == 0 and "STATE Defender for Endpoint sensor: Stopped" in out, out


def test_a_sensor_that_cannot_be_read_refuses(box):
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, box.services + r"\Sense"))
    broken = "function Get-Service { [CmdletBinding()] param($Name) throw 'denied' }\n"
    code, out = box.run("rustdesk", PASSWORDS[3], broken)
    assert code == 1 and "sensor runs could not be read" in out and box.got is None, out


def test_the_real_audit_query_answers(box):
    script = box.script
    fakes = FAKES.split("$global:RustDeskStatus", 1)[1]  # everything but the ShopPcAudit fake
    code, out, _ = run_piped(script, ["someone", "rustdesk-check", "-", "-", "END"], box.tmp,
                             "$global:RustDeskStatus" + fakes)
    assert "STATE audit process creation: " in out and "audit process creation: UNKNOWN" not in out, out
    assert "(flags " in out


@pytest.mark.parametrize(("change", "says"), [
    ("version", "RustDesk is 1.4.0, not 1.3.8"),
    ("image", "the RustDesk service does not run the installed rustdesk.exe"),
    ("no service", "the RustDesk service does not run the installed rustdesk.exe"),
])
def test_another_rustdesk_is_refused(box, change, says):
    if change == "version":
        _build_exe(box.exe, "1.4.0.0")
    elif change == "image":
        box.service(r'"C:\Somewhere\rustdesk.exe" --service')
    else:
        subprocess.run(["reg", "delete", "HKCU\\" + box.services + r"\RustDesk", "/f"], check=True,
                       capture_output=True)
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED") and says in out, out
    assert box.got is None


@pytest.mark.parametrize(("mode", "says"), [
    ("refuse", "Installation and administrative privileges required!"),
    ("leak", "bad value ***"),
])
def test_an_answer_other_than_done_fails_and_never_shows_the_password(box, mode, says):
    box.answers(mode)
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and out.rstrip().endswith("RESULT: FAILED"), out
    assert says in out and "did not answer Done!" in out and PASSWORDS[3] not in out


def test_a_run_that_does_not_end_is_stopped_and_fails(box):
    box.answers("sleep")
    original = "$RunLimitMs = 30000"
    assert original in box.script
    script = box.script.replace(original, "$RunLimitMs = 3000")
    started = time.monotonic()
    code, out = box.run("rustdesk", PASSWORDS[3], script=script)
    assert code == 1 and "did not end within 3 s and was stopped" in out, out
    assert "STATE RustDesk password: UNKNOWN" in out and time.monotonic() - started < 25


def test_another_password_left_in_the_service_config_fails(box):
    """Done! came, but the server did not store it: the old password must not read as this one."""
    box.config.write_text("enc_id = 'x'\npassword = '00b2xk'\n")
    box.answers("done")
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and "holds another password than the one this run gave RustDesk" in out, out


def test_done_without_a_stored_password_fails(box):
    box.answers("done")
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and "holds no permanent password" in out and out.rstrip().endswith("RESULT: FAILED"), out


def test_the_same_password_again_is_ok_with_a_note(box):
    assert box.run("rustdesk", PASSWORDS[3])[0] == 0
    before = box.stored()
    box.answers("done")  # RustDesk skips the write for an equal password
    code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 0 and "unchanged: the service config already held this password" in out and "NOTE" in out, out
    assert box.stored() == before


def test_a_password_in_a_table_is_not_the_permanent_password(box):
    box.config.write_text("enc_id = 'x'\n\n[socks]\npassword = 'other'\n")
    code, out = box.run("rustdesk-check")
    assert code == 0 and "STATE permanent password: not set" in out, out


def test_a_stopped_service_fails_the_check(box):
    code, out = box.run("rustdesk-check", None, "$global:RustDeskStatus = 'Stopped'\n")
    assert code == 1 and "WARNING: the RustDesk service is not running" in out and "RESULT: FAILED" in out, out


@pytest.mark.parametrize("lines", [
    ["someone", "rustdesk", "-", "-", "END"],  # no password
    ["someone", "rustdesk-check", "-", b64("x" + secrets.token_hex(8)), "END"],  # a password for the check
    ["someone", "rustdesk", b64("old"), b64("x" + secrets.token_hex(8)), "END"],  # a current password
    ["someone", "rustdesk", "-", b64("x" * 128), "END"],  # RustDesk would store an empty one
    ["someone", "rustdesk", "-", b64("x" + secrets.token_hex(8))],  # no END
    ["someone", "change", "-", b64("x" + secrets.token_hex(8)), "END"],  # an account mode
    ["someone", "rustdesk", "-", "%%%", "END"],
])
def test_input_that_does_not_fit_changes_nothing(box, lines):
    code, out = box.run("", lines=lines)
    assert code == 1 and out.rstrip().endswith("RESULT: REFUSED"), out
    assert box.got is None


def test_a_held_lock_refuses_and_reads_nothing(box):
    with RustDeskMutex(owned=True):
        code, out = box.run("rustdesk", PASSWORDS[3])
    assert code == 1 and "another run is active" in out and out.rstrip().endswith("RESULT: REFUSED"), out
    assert box.got is None and "STATE rustdesk.exe" not in out


def test_the_lock_is_released_after_the_run(box):
    process = start_piped(box.script, ["someone", "rustdesk-check", "-", "-", "END"], box.tmp, FAKES)
    code, out, _ = finish_piped(process)
    assert code == 0, out
    with RustDeskMutex():  # a lock only dropped by the exit would be abandoned for the holder
        pass


def test_no_password_reaches_the_powershell_event_log(box):
    """Module and script block logging on: the rustdesk mode must leave the password in no 4103/4104 event."""
    policies = r"SOFTWARE\Policies\Microsoft\Windows\PowerShell"
    existed = powershell(f"Test-Path 'HKLM:\\{policies}'") == "True"
    assert not existed, "the runner already has a PowerShell policy: this test would overwrite it"
    password, marker = PASSWORDS[3], "Dd4!" + secrets.token_hex(8)
    try:
        powershell(f"""$ErrorActionPreference='Stop'; $p = 'HKLM:\\{policies}'
New-Item "$p\\ModuleLogging\\ModuleNames" -Force | Out-Null; New-Item "$p\\ScriptBlockLogging" -Force | Out-Null
New-ItemProperty "$p\\ModuleLogging" EnableModuleLogging -Value 1 -PropertyType DWord | Out-Null
New-ItemProperty "$p\\ModuleLogging\\ModuleNames" '*' -Value '*' -PropertyType String | Out-Null
New-ItemProperty "$p\\ScriptBlockLogging" EnableScriptBlockLogging -Value 1 -PropertyType DWord | Out-Null""")
        code, out = box.run("rustdesk", password)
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
"$($text.Contains($env:MARKER)) $($text.Contains($env:SECRET)) $($text.Contains($env:ENCODED))"
""", MARKER=marker, SECRET=password, ENCODED=b64(password))
    assert found == "True False False"


def test_the_script_is_ascii():
    assert SCRIPT.isascii()  # Windows PowerShell 5.1 reads a BOM-less file in the ANSI page
