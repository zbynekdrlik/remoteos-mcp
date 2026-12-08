# RustDesk's permanent password on a shop PC. Sent over SSH by set-autologon.sh, after ssh-lib.ps1.
# RustDesk 1.3.8 takes it only as a process argument (rustdesk.exe --password <value>), and the owner allows that
# ONLY on a PC that does not record process command lines (his exception of 8.12.2026, #141). So before the value
# goes anywhere this script reads, and never changes, what could record it, and refuses if it may be recorded.
# stdin: line 1 was ssh-lib.ps1 + this script (the bootstrap read it), then the account, the mode, "-", the password
# (base64 UTF-8, "-" = none) and END. Without END nothing runs. ASCII only (Windows PowerShell 5.1).
#
# Modes: rustdesk-check (reads only), rustdesk (sets the permanent password)
# The contract is autologon.ps1's: the last line is "RESULT: OK <mode>" (exit 0), "RESULT: REFUSED" (THIS run changed
# nothing) or "RESULT: FAILED" (both exit 1). rustdesk-check ends OK only when rustdesk would be allowed to run.
# One run at a time: its own machine-wide lock (ssh-lib.ps1's Enter-Lock), held from the first line to the result.
# The password never goes to a cmdlet or function as text (module logging would record it), only to .NET methods,
# and it is never printed, nor its length or a hash. RustDesk stores it encrypted (hbb_common password_security:
# a fixed nonce, so the same password gives the same text); that text is compared here and never printed either.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$LockName = 'Global\remoteos-shop-pc-rustdesk'
$AuditKey = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Policies\System\Audit'
$Services = 'HKLM:\SYSTEM\CurrentControlSet\Services'
$Exe = Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'
# The service runs as SYSTEM; RustDesk maps its profile to LocalService (hbb_common config.rs, patch())
$Config = Join-Path $env:SystemRoot 'ServiceProfiles\LocalService\AppData\Roaming\RustDesk\config\RustDesk.toml'
# rustdesk.exe --password stores the same text in this account's own config first (ipc.rs set_permanent_password),
# and logs its arguments to its own log folder, named after the first argument (core_main.rs, before --password is
# handled). So it runs with RUST_LOG=off, and anything written to that folder during the run fails it. Both paths
# ($UserConfig, $LogDir) are set after the lock, inside the try: a profile that is not loaded must end as REFUSED.
# With ssh's 8 s to connect, two compiles, 4 s for the output and 15 s for the store, this stays inside the
# wrapper's 90 s
$RunLimitMs = 30000
$StoreLimitS = 15
$S = @{ Stage = 'taking the lock'; Mutex = $null; Kind = ''; Account = $null; Mode = ''; Cur = $null; New = $null
        Password = 'not changed by this run'; Before = $null
        Compare = 'compare "config written" with the rustdesk-check recorded before it.' }

function Read-Config([string]$Path) {
    # -> Exists, Value (the stored text of the top-level password, '' = none), Written
    if (-not [IO.File]::Exists($Path)) { return @{ Exists = $false; Value = ''; Written = $null } }
    $written = [IO.File]::GetLastWriteTime($Path)
    $value = ''
    # ReadWrite: RustDesk may hold the file open for writing; a plain open would fail with a sharing violation
    $stream = New-Object IO.FileStream($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try { $lines = (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd() -split "`r?`n" } finally { $stream.Dispose() }
    foreach ($line in $lines) {
        if ($line -match '^\s*\[') { break }  # a table: socks5 has a password of its own
        if ($line -match "^\s*password\s*=\s*(?:'([^']*)'|`"((?:[^`"\\]|\\.)*)`")\s*$") {
            $value = "$($Matches[1])$($Matches[2])"
        }
    }
    return @{ Exists = $true; Value = $value; Written = $written }
}

function Test-Key([string]$Path) {
    # Test-Path says $false also when the key cannot be read: that must not count as absent
    try { Get-Item -LiteralPath $Path | Out-Null; return $true } catch [Management.Automation.ItemNotFoundException] { return $false }
}

function Get-LogSizes {
    # -> file name -> length in RustDesk's --password log folder
    $sizes = @{}
    if ([IO.Directory]::Exists($LogDir)) {
        foreach ($file in [IO.Directory]::GetFiles($LogDir)) { $sizes[[IO.Path]::GetFileName($file)] = (New-Object IO.FileInfo $file).Length }
    }
    return $sizes
}

function Get-OldLogs {
    # -> the names of non-empty files in RustDesk's --password log folder: an earlier run without RUST_LOG=off
    if (-not [IO.Directory]::Exists($LogDir)) { return , @() }
    return , @([IO.Directory]::GetFiles($LogDir) | Where-Object { (New-Object IO.FileInfo $_).Length -gt 0 } |
               ForEach-Object { [IO.Path]::GetFileName($_) })
}

function Get-Problems {
    # -> what stops the rustdesk mode, empty when it may run. Reads only; prints what it found.
    $problems = @()
    $image = ''
    if (Test-Path -LiteralPath "$Services\RustDesk") { $image = "$((Get-ItemProperty -LiteralPath "$Services\RustDesk").ImagePath)" }
    $path = ''
    if ($image -match '^\s*"([^"]+)"') { $path = $Matches[1] } elseif ($image -match '^\s*(\S+)') { $path = $Matches[1] }
    $path = [Environment]::ExpandEnvironmentVariables($path)
    if (-not $path -or [IO.Path]::GetFullPath($path) -ine [IO.Path]::GetFullPath($Exe)) {
        $problems += 'the RustDesk service does not run the installed rustdesk.exe'
    }
    if (-not [IO.File]::Exists($Exe)) {
        Say 'STATE rustdesk.exe: absent'
        $problems += 'rustdesk.exe is not installed'
    } else {
        $v = [Diagnostics.FileVersionInfo]::GetVersionInfo($Exe)
        $version = "$($v.FileMajorPart).$($v.FileMinorPart).$($v.FileBuildPart)"
        Say "STATE rustdesk.exe: version $version"
        # The exception and the source that was read are 1.3.8's: another version may treat --password differently
        if ($version -cne '1.3.8') { $problems += "RustDesk is $version, not 1.3.8" }
    }

    Say 'INFO: the command-line check reads only, and changes nothing'
    $policy = $null
    try {
        $policy = 'not set'
        if (Test-Key $AuditKey) {
            $p = Get-ItemProperty -LiteralPath $AuditKey
            if ($p.PSObject.Properties['ProcessCreationIncludeCmdLine_Enabled']) { $policy = "$($p.ProcessCreationIncludeCmdLine_Enabled)" }
        }
        Say "STATE policy ProcessCreationIncludeCmdLine_Enabled: $policy"
    } catch {
        $policy = $null
        Say "STATE policy ProcessCreationIncludeCmdLine_Enabled: UNKNOWN, could not be read ($(Get-Reason $_))"
    }
    $audit = $null
    try {
        $flags = [ShopPcAudit]::ProcessCreation()
        if ($flags -lt 0) { throw "error $(-$flags)" }
        # A per-user policy can add Success for this account alone (1 = Success included)
        $user = [ShopPcAudit]::PerUser()
        if ($user -lt 0) { throw "per-user policy: error $(-$user)" }
        $audit = (($flags -band 1) -ne 0) -or (($user -band 1) -ne 0)
        $text = 'no Success'
        if ($audit) { $text = 'Success' }
        Say "STATE audit process creation: $text (flags $flags, this account's own $user)"
    } catch {
        $audit = $null
        Say "STATE audit process creation: UNKNOWN, could not be read ($(Get-Reason $_))"
    }
    # Allowed when either is known to be off: a 4688 event needs both
    $off = (($null -ne $policy -and $policy -cne '1') -or ($false -eq $audit))
    if (-not $off) { $problems += 'process creation events may hold command lines (policy and audit not both readable, or both on)' }
    # Two recorders of command lines that need neither of them. A renamed Sysmon is not found.
    try {
        $sysmon = @('SysmonDrv', 'Sysmon', 'Sysmon64' | Where-Object { Test-Key "$Services\$_" })
        if ($sysmon) {
            Say "STATE Sysmon: installed ($($sysmon -join ', '))"
            $problems += 'Sysmon is installed and records command lines'
        } else { Say 'STATE Sysmon: not found' }
    } catch {
        Say "STATE Sysmon: UNKNOWN, could not be read ($(Get-Reason $_))"
        $problems += 'whether Sysmon is installed could not be read'
    }
    try {
        $sense = 'not installed'
        if (Test-Key "$Services\Sense") { $sense = "$((Get-Service -Name 'Sense').Status)" }
        Say "STATE Defender for Endpoint sensor: $sense"
        if (@('not installed', 'Stopped') -notcontains $sense) { $problems += 'the Defender for Endpoint sensor runs and records command lines' }
    } catch {
        Say "STATE Defender for Endpoint sensor: UNKNOWN, could not be read ($(Get-Reason $_))"
        $problems += 'whether the Defender for Endpoint sensor runs could not be read'
    }
    # They may hold a password in plain text, and RustDesk renames its current log at start (flexi_logger rotation),
    # which the check after the run could not tell from a new write: so the owner decides before anything runs
    $old = Get-OldLogs
    if ($old.Count) {
        Say "STATE RustDesk --password log folder: $($old.Count) non-empty file(s) from an earlier run: $($old -join ', ')"
        $problems += "RustDesk's --password log folder has non-empty files from an earlier run, which may hold a password in plain text: tell the owner, delete them only with his OK"
    }
    return , $problems
}

function Write-State {
    # -> $true when all of it could be read
    $complete = $true
    if ($S.Mode -ceq 'rustdesk') { Say "STATE RustDesk password: $($S.Password)" }
    try {
        $service = Get-Service -Name 'RustDesk'
        Say "STATE RustDesk service: $($service.Status), start $($service.StartType)"
        if ("$($service.Status)" -ne 'Running') { $complete = $false; Say 'WARNING: the RustDesk service is not running' }
    } catch {
        $complete = $false
        Say "STATE RustDesk service: UNKNOWN, could not be read ($(Get-Reason $_))"
    }
    try {
        $now = Read-Config $Config
        if (-not $now.Exists) {
            $complete = $false
            Say 'STATE service config: absent'
        } else {
            $set = 'not set'
            if ($now.Value) { $set = 'set' }
            $before = ''
            if ($S.Mode -ceq 'rustdesk') {
                $before = ' (at the start of this run: not read)'
                if ($S.Before) {
                    $was = 'not set'
                    if ($S.Before.Value) { $was = 'set' }
                    $before = " (at the start of this run: $was)"
                }
            }
            Say "STATE permanent password: $set$before"
            Say "STATE config written: $(Format-Time $now.Written)"
        }
    } catch {
        $complete = $false
        Say "STATE service config: UNKNOWN, could not be read ($(Get-Reason $_))"
    }
    return $complete
}

$ok = $false
$code = 1
try {
try {
    Enter-Lock
    $S.Stage = 'finding this account''s profile'
    $Roaming = [Environment]::GetFolderPath('ApplicationData')
    if (-not $Roaming) { Stop-Refused 'this account has no loaded profile (ApplicationData)' }
    $UserConfig = Join-Path $Roaming 'RustDesk\config\RustDesk.toml'
    $LogDir = Join-Path $Roaming 'RustDesk\log\password'
    $S.Stage = 'reading the input'
    $S.Account = "$([Console]::In.ReadLine())".Trim()
    $S.Mode = "$([Console]::In.ReadLine())".Trim()
    $S.Cur = "$([Console]::In.ReadLine())".Trim()
    $S.New = "$([Console]::In.ReadLine())".Trim()
    if ("$([Console]::In.ReadLine())".Trim() -cne 'END') { $S.Cur = $null; $S.New = $null; Stop-Refused 'the input is incomplete' }
    if ($S.Account -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9._-]{0,19}\z') { Stop-Refused 'the account name is not valid' }
    if (@('rustdesk-check', 'rustdesk') -cnotcontains $S.Mode) { $S.New = $null; Stop-Refused 'the mode is not valid' }
    if ($S.Cur -cne '-') { $S.Cur = $null; $S.New = $null; Stop-Refused 'RustDesk takes no current password' }
    $S.Cur = $null
    if ($S.New -ceq '-') { $S.New = $null } else {
        $value = $null
        try { $value = (New-Object Text.UTF8Encoding($false, $true)).GetString([Convert]::FromBase64String($S.New)) }
        catch { $S.New = $null; Stop-Refused 'the password did not arrive intact' }
        $S.New = $value
        $value = $null
        # Over 128 characters RustDesk 1.3.8 stores an empty one (encrypt_str_or_original); 127 matches the wrapper
        if (-not $S.New -or $S.New.Length -gt 127 -or $S.New -match '[\x00-\x1f\x7f]') { Stop-Refused 'the password is not usable' }
    }
    if ([bool]$S.New -ne ($S.Mode -ceq 'rustdesk')) { Stop-Refused 'the password does not fit the mode' }

    $S.Stage = 'loading the Windows functions'
    if (-not ('ShopPcAudit' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class ShopPcAudit {
  [StructLayout(LayoutKind.Sequential)] struct Info { public Guid Sub; public uint Flags; public Guid Category; }
  [StructLayout(LayoutKind.Sequential)] struct Luid { public uint Low; public int High; }
  [StructLayout(LayoutKind.Sequential)] struct Privilege { public int Count; public Luid Id; public uint Attributes; }
  [DllImport("advapi32.dll", SetLastError=true)] [return: MarshalAs(UnmanagedType.U1)] static extern bool AuditQuerySystemPolicy(Guid[] subs, uint count, out IntPtr info);
  [DllImport("advapi32.dll", SetLastError=true)] [return: MarshalAs(UnmanagedType.U1)] static extern bool AuditQueryPerUserPolicy(byte[] sid, Guid[] subs, uint count, out IntPtr info);
  [DllImport("advapi32.dll")] static extern void AuditFree(IntPtr p);
  static readonly Guid ProcessCreationGuid = new Guid("0CCE922B-69AE-11D9-BED3-505054503030");
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
  [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool LookupPrivilegeValueW(string sys, string name, out Luid id);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool AdjustTokenPrivileges(IntPtr token, bool none, ref Privilege state, int size, IntPtr old, IntPtr oldSize);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  static void EnableSecurityPrivilege() {
    IntPtr token;
    // SeSecurityPrivilege, as auditpol uses it; without it the query may be denied
    if (OpenProcessToken(GetCurrentProcess(), 0x28, out token)) {
      Privilege p = new Privilege(); p.Count = 1; p.Attributes = 2;
      if (LookupPrivilegeValueW(null, "SeSecurityPrivilege", out p.Id)) { AdjustTokenPrivileges(token, false, ref p, 0, IntPtr.Zero, IntPtr.Zero); }
      CloseHandle(token);
    }
  }
  static long Read(IntPtr info) {
    try { return ((Info)Marshal.PtrToStructure(info, typeof(Info))).Flags; } finally { AuditFree(info); }
  }
  // -> the system's audit flags of "Process Creation" (1 Success, 2 Failure), or -(Windows error)
  public static long ProcessCreation() {
    EnableSecurityPrivilege();
    IntPtr info;
    if (!AuditQuerySystemPolicy(new Guid[] { ProcessCreationGuid }, 1, out info)) { return -(long)Marshal.GetLastWin32Error(); }
    return Read(info);
  }
  // -> this account's own per-user flags (1 Success included), 0 when it has none, or -(Windows error)
  public static long PerUser() {
    EnableSecurityPrivilege();
    System.Security.Principal.SecurityIdentifier sid = System.Security.Principal.WindowsIdentity.GetCurrent().User;
    byte[] raw = new byte[sid.BinaryLength];
    sid.GetBinaryForm(raw, 0);
    IntPtr info;
    if (!AuditQueryPerUserPolicy(raw, new Guid[] { ProcessCreationGuid }, 1, out info)) {
      int error = Marshal.GetLastWin32Error();
      if (error == 2) { return 0; }  // ERROR_FILE_NOT_FOUND: no per-user policy for this account
      return -(long)error;
    }
    return Read(info);
  }
}
'@
    }
    if (-not ('ShopPcRustDesk' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.Diagnostics; using System.Text;
public static class ShopPcRustDesk {
  // Windows' argument rules (as RustDesk's Rust std reads them): backslashes count only before a quote
  public static string Quote(string s) {
    StringBuilder b = new StringBuilder("\"");
    int slashes = 0;
    foreach (char c in s) {
      if (c == '\\') { slashes++; continue; }
      if (c == '"') { b.Append('\\', slashes * 2 + 1); } else { b.Append('\\', slashes); }
      b.Append(c);
      slashes = 0;
    }
    b.Append('\\', slashes * 2);
    return b.Append('"').ToString();
  }
  // -> { exit code or "timeout", the output with the password replaced by *** }
  public static string[] SetPassword(string exe, string password, int ms) {
    ProcessStartInfo i = new ProcessStartInfo(exe, "--password " + Quote(password));
    i.UseShellExecute = false; i.CreateNoWindow = true;
    i.EnvironmentVariables["RUST_LOG"] = "off";  // its log would hold the arguments (flexi_logger reads RUST_LOG)
    i.RedirectStandardInput = true; i.RedirectStandardOutput = true; i.RedirectStandardError = true;
    using (Process p = Process.Start(i)) {
      i.Arguments = "";
      p.StandardInput.Close();
      var output = p.StandardOutput.ReadToEndAsync();
      var errors = p.StandardError.ReadToEndAsync();
      string code = "timeout";
      if (p.WaitForExit(ms)) { p.WaitForExit(); code = p.ExitCode.ToString(); } else { try { p.Kill(); } catch (Exception) { } }
      string text = "";
      if (output.Wait(2000)) { text += output.Result; }
      if (errors.Wait(2000)) { text += errors.Result; }
      return new string[] { code, text.Replace(password, "***") };
    }
  }
}
'@
    }

    $S.Stage = 'reading RustDesk and the command-line check'
    $S.Before = Read-Config $Config
    $problems = Get-Problems
    if ($problems.Count) { Stop-Refused ($problems -join '; ') }

    if ($S.Mode -ceq 'rustdesk') {
        $sizes = Get-LogSizes
        $S.Stage = 'running rustdesk.exe --password'
        $S.Password = 'UNKNOWN, rustdesk.exe was started'
        $r = [ShopPcRustDesk]::SetPassword($Exe, $S.New, $RunLimitMs)
        $lines = @("$($r[1])" -split "`r?`n" | Where-Object { $_.Trim() })
        foreach ($line in ($lines | Select-Object -First 10)) { Say "rustdesk.exe: $line" }
        # With RUST_LOG=off nothing may be written there. By size, not by content: Rust's {:?} escapes characters
        # in ways a search could miss.
        $S.Stage = 'checking RustDesk''s log'
        $now = Get-LogSizes
        $written = @($now.Keys | Where-Object { $now[$_] -gt 0 -and $now[$_] -ne $sizes[$_] } | Sort-Object)
        if ($written) {
            Stop-Failed "RustDesk wrote to its --password log folder during this run ($($written -join ', ')): it may hold the password in plain text. Tell the owner at once; delete the file only with his OK"
        }
        if ($r[0] -ceq 'timeout') { Stop-Failed "rustdesk.exe did not end within $($RunLimitMs / 1000) s and was stopped" }
        if (-not $lines -or $lines[-1].Trim() -cne 'Done!') { Stop-Failed "rustdesk.exe did not answer Done! (exit code $($r[0]))" }
        # Done! = the running RustDesk server got it over IPC; it stores it a moment later
        $S.Stage = 'reading the service config back'
        $S.Password = 'UNKNOWN, RustDesk answered Done! but the service config was not read back'
        # rustdesk.exe stored the same text in this account's config first: the key is the PC's ID and the nonce is
        # fixed, so the service's text must be equal to it (hbb_common password_security.rs)
        $mine = (Read-Config $UserConfig).Value
        if (-not $mine) { Stop-Failed "this account's RustDesk config holds no password after Done!, so there is nothing to compare with" }
        $deadline = [DateTime]::UtcNow.AddSeconds($StoreLimitS)
        do {
            $after = Read-Config $Config
            if ($after.Value -ceq $mine) { break }
            Start-Sleep -Milliseconds 500
        } while ([DateTime]::UtcNow -lt $deadline)
        if (-not $after.Value) { Stop-Failed "the service config holds no permanent password after $StoreLimitS s" }
        if ($after.Value -cne $mine) {
            Stop-Failed "after $StoreLimitS s the service config holds another password than the one this run gave RustDesk"
        }
        if ($after.Value -cne $S.Before.Value) {
            $S.Password = 'set, read back: the service config changed in this run'
        } else {
            $S.Password = 'read back, unchanged: the service config already held this password'
            Say 'NOTE: RustDesk answered Done! and its config did not change: the same password was already set.'
        }
    }
    $ok = $true
} catch {
    if ($S.Kind) { $text = $_.Exception.Message } else { $S.Kind = 'FAILED'; $text = Get-Reason $_ }
    Say "$($S.Kind), stage: $($S.Stage): $text"
}

if ($S.Mutex) {
    $complete = Write-State
} else {
    $complete = $false
    Say 'STATE RustDesk password: UNKNOWN, another run may be changing it'
    Say 'WARNING: when the other run has ended, run rustdesk-check: only one that got the lock counts.'
}
if ($ok -and -not $complete) { $ok = $false; $S.Kind = 'FAILED'; Say 'FAILED, stage: reading the final state' }
$S.Cur = $null; $S.New = $null
if ($ok) { Say "RESULT: OK $($S.Mode)"; $code = 0 } else { Say "RESULT: $($S.Kind)" }
} finally {
    # Every end comes through here. An error in it makes the exit code 1: after OK the wrapper then says UNKNOWN.
    if ($S.Mutex) { $S.Mutex.ReleaseMutex(); $S.Mutex.Dispose() }
}
exit $code
