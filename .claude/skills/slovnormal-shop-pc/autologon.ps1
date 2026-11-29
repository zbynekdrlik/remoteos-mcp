# The password and the automatic sign-in of a shop PC's admin account. Sent over SSH by set-autologon.sh.
# stdin: line 1 was this script (the bootstrap read it), then the account, the mode, the current and the new
# password (base64 UTF-8, "-" = none) and END. Without END nothing runs: a cut transfer must never set half
# a password. ASCII only (Windows PowerShell 5.1).
#
# Modes: check (reads only), signin, change[-unlock][-signin], reset[-signin]
#   change  the user's own old->new change, so data protected by the password survives
#   unlock  lifts "User may not change password" for the change; on an administrator it can stay lifted (1322)
#   reset   an administrator reset without the current password: saved browser passwords may be lost
#   signin  stores the password as the LSA secret DefaultPassword, never as readable text in the registry
#
# The contract: $S holds the stage and what is known. It is set to UNKNOWN BEFORE a call that changes
# something. Every end prints the state, then "RESULT: OK <mode>" (exit 0), "RESULT: REFUSED" or "RESULT: FAILED"
# (both exit 1) as the last line. REFUSED means that THIS run changed nothing. When the lock was refused, that says
# nothing about the PC: another run may be changing it. The wrapper accepts nothing else.
# One run at a time on a PC, check included: a machine-wide lock is held from the first line to the result. A run
# that does not get it reads nothing and calls nothing unchanged. A killed run's lock normally goes away with it
# (Windows removes a mutex with its last handle), so NO note about it proves nothing: only PasswordLastSet from
# a check recorded before that run tells whether the password changed.
# A password never goes to a cmdlet or function as text: module logging would record it.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$W = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
$LockName = 'Global\remoteos-shop-pc-account'
$S = @{ Stage = 'taking the lock'; Mutex = $null; Kind = ''; Account = $null; Mode = ''; Cur = $null; New = $null
        Password = 'not changed by this run'; Secret = 'not changed by this run'; Before = $null
        Unfinished = $false; SignInBroken = $false; Lookup = $null
        FlagTouched = $false; FlagProblem = $null; FlagTolerated = $false }

function Say([string]$Text) {
    # Straight to the console and flushed: what has happened is out before the next call can fail
    [Console]::Out.WriteLine($Text)
    [Console]::Out.Flush()
}

function Stop-Refused([string]$Text) {
    # Only before the first change
    $S.Kind = 'REFUSED'
    throw (New-Object ApplicationException "$Text; nothing was changed")
}

function Stop-Failed([string]$Text) {
    $S.Kind = 'FAILED'
    throw (New-Object ApplicationException $Text)
}

function Stop-Locked([string]$Text) {
    $S.Kind = 'REFUSED'
    throw (New-Object ApplicationException "$Text; this run changed nothing")
}

function Enter-Lock {
    # Only Administrators and SYSTEM may use the lock. Any account can make a Global\ name first, so one that
    # was already there must be theirs alone: otherwise somebody else could hold it, or let a second run in.
    $sid = [Security.Principal.SecurityIdentifier]
    $admins = 'S-1-5-18', 'S-1-5-32-544'
    $problem = ''
    try {
        $security = New-Object Security.AccessControl.MutexSecurity
        $security.SetSecurityDescriptorSddlForm('O:BAD:P(A;;0x1f0001;;;SY)(A;;0x1f0001;;;BA)')
        $new = $false
        $mutex = New-Object Threading.Mutex($false, $LockName, ([ref]$new), $security)
        $found = $mutex.GetAccessControl()
        if ($admins -notcontains $found.GetOwner($sid).Value) { $problem = 'its owner is another account' }
        foreach ($rule in $found.GetAccessRules($true, $true, $sid)) {
            if ($rule.AccessControlType -eq 'Allow' -and $admins -notcontains $rule.IdentityReference.Value) {
                $problem = 'another account has rights to it'
            }
        }
    } catch { $problem = "it could not be opened ($(Get-Reason $_))" }
    if ($problem) { Stop-Locked "the lock $LockName cannot be trusted: $problem" }
    try {
        if (-not $mutex.WaitOne(0)) { $mutex.Dispose(); Stop-Locked 'another run is active on this PC' }
    } catch [Threading.AbandonedMutexException] {
        # It is ours now. Nothing has been read yet, so all of the state below is read after this
        Say 'NOTE: an earlier run ended without releasing the lock. What it did is not known: compare PasswordLastSet with the check recorded before it. The state is read again now.'
    }
    $S.Mutex = $mutex
}

function Get-Reason($ErrorRecord) {
    $x = $ErrorRecord.Exception
    while ($x -is [System.Management.Automation.MethodInvocationException] -and $x.InnerException) { $x = $x.InnerException }
    $text = "$($x.GetType().Name): $($x.Message)"
    foreach ($secret in @($S.Cur, $S.New)) { if ($secret) { $text = $text.Replace($secret, '***') } }
    return $text
}

function Test-LastAdministrator($ErrorRecord) {
    # 1322, "Cannot remove the last Administrator". Measured on windows-latest (PowerShell 5.1, tests_windows):
    # Windows refuses to set this restriction on an administrator account, even when another one is enabled.
    # On other Windows versions it is not measured. Set-LocalUser then
    # throws a plain InvalidOperationException with a localized text and no number, and it uses that type for
    # other refusals too. So without the number in its own field, the account must be an administrator.
    $possible = $false
    for ($x = $ErrorRecord.Exception; $x; $x = $x.InnerException) {
        if ($x.PSObject.Properties['NativeErrorCode'] -and $x.NativeErrorCode -eq 1322) { return $true }
        if ($x.GetType() -eq [InvalidOperationException]) { $possible = $true }
    }
    if (-not $possible) { return $false }
    try {
        return ([ShopPcAccount]::AdministratorSids() -contains "$($S.Before.SID)")
    } catch {
        Say "The administrators could not be listed: $(Get-Reason $_)"
        return $false
    }
}

function Get-Winlogon {
    $p = Get-ItemProperty -LiteralPath $W
    $names = @($p.PSObject.Properties | ForEach-Object { $_.Name })
    return @{ Auto = "$($p.AutoAdminLogon)"; User = "$($p.DefaultUserName)"; Domain = "$($p.DefaultDomainName)"
              Readable = ($names -contains 'DefaultPassword'); Count = ($names -contains 'AutoLogonCount') }
}

function Get-SignInState($Winlogon) {
    # -> 'on' or 'off' for this account, or 'possibly': its name with a domain that is not this computer, e.g.
    # the name from before a rename. Only a domain\user that Windows resolves to another SID is another account.
    $user = $Winlogon.User; $domain = $Winlogon.Domain
    if ($user -match '^([^\\]*)\\(.+)$') { $domain = $Matches[1]; $user = $Matches[2] }
    if ($Winlogon.Auto -ne '1') { return 'off' }
    if ($user -like "$($S.Account)@*") { return 'possibly' }
    if ($user -ine $S.Account) { return 'off' }
    if (@('', '.', $env:COMPUTERNAME) -contains $domain) { return 'on' }
    if (-not $S.Before) { return 'possibly' }
    # One lookup per name: a domain that stops answering must not change the answer within a run
    $full = "$domain\$user"
    if (-not $S.Lookup -or $S.Lookup.Name -cne $full) {
        $found = ''  # not resolved, whatever the reason: not proven to be another account
        try {
            $name = New-Object Security.Principal.NTAccount($domain, $user)
            $found = $name.Translate([Security.Principal.SecurityIdentifier]).Value
        } catch { $found = '' }
        $S.Lookup = @{ Name = $full; Sid = "$found" }
    }
    if (-not $S.Lookup.Sid) { return 'possibly' }
    if ($S.Lookup.Sid -eq "$($S.Before.SID)") { return 'on' }
    return 'off'
}

function Format-Time($Time) {
    if ($null -eq $Time) { return 'never' }
    return $Time.ToString('yyyy-MM-dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)
}

function Write-State {
    # -> $true when all of it could be read
    $complete = $true
    $check = $S.Mode -ceq 'check'
    if ($check) {
        Say 'INFO: a check cannot tell whether an earlier run changed the password. Compare "PasswordLastSet: now" with the check recorded right before that run; without one it stays UNKNOWN.'
    } else { Say "STATE password: $($S.Password)" }
    if (-not $S.Account) { Say 'STATE account, Winlogon: not read'; return $false }
    try {
        $u = Get-LocalUser -Name $S.Account
        # A check changes nothing, so its own first read says nothing about the time before it
        $lastSet = ''; $flag = ''
        if (-not $check) {
            $lastSet = 'not read'; $flag = 'not read'
            if ($S.Before) { $lastSet = Format-Time $S.Before.PasswordLastSet; $flag = $S.Before.UserMayChangePassword }
            $lastSet = " (at the start of this run: $lastSet)"; $flag = " (at the start of this run: $flag)"
        }
        Say "STATE PasswordLastSet: now $(Format-Time $u.PasswordLastSet)$lastSet"
        Say "STATE user may change password: now $($u.UserMayChangePassword)$flag"
        Say "STATE password expires: $(Format-Time $u.PasswordExpires)"
        if ($u.PasswordExpires) {
            Say 'WARNING: the password expires, and the automatic sign-in stops working then. Tell the owner; change it only with the OK.'
        }
        if ($S.FlagTouched -and $u.UserMayChangePassword -and -not $S.FlagTolerated -and -not $S.FlagProblem) {
            $S.FlagProblem = 'it still reads as on'
        }
    } catch {
        $complete = $false
        Say "STATE account: UNKNOWN, could not be read ($(Get-Reason $_))"
    }
    try {
        if ('ShopPcAccount' -as [type]) {
            $age = [ShopPcAccount]::MaxPasswordAgeSeconds()
            if ($age -lt 0) { throw "error $(-$age)" }
            if ($age -eq 4294967295) { Say 'STATE policy, maximum password age: no limit' }
            else { Say "STATE policy, maximum password age: $([math]::Round($age / 86400, 1)) days" }
        }
    } catch {
        $complete = $false
        Say "STATE policy, maximum password age: could not be read ($(Get-Reason $_))"
    }
    if (-not $check) { Say "STATE sign-in secret (LSA): $($S.Secret)" }
    try {
        $now = Get-Winlogon
        Say ("STATE Winlogon: AutoAdminLogon=$($now.Auto) DefaultUserName=$($now.User) DefaultDomainName=$($now.Domain) " +
             "readable DefaultPassword=$($now.Readable) AutoLogonCount=$($now.Count)")
        if ($S.Unfinished) {
            # Whichever account Winlogon names: the one secret may be another account's, or Winlogon half written
            Say 'WARNING: the automatic sign-in was not finished. Run signin until it ends with OK; do not restart the PC before that.'
        }
        if ($now.Auto -eq '1' -and $now.Readable) {
            Say 'WARNING: the sign-in is ON and the registry holds a readable DefaultPassword, which may be used instead of the secret. Run signin; do not restart the PC before that.'
        }
        $state = Get-SignInState $now
        if ($state -eq 'possibly') {
            $S.SignInBroken = $true
            Say 'WARNING: the automatic sign-in may be on for this account, under a name that is not this computer (an old computer name?). First confirm with the owner that this account is the one that should sign in, and get the OK. Then run signin with the valid password, or a -signin mode; do not restart the PC before that.'
        }
        if ($state -eq 'on' -and $S.Secret -ne 'stored and read back') {
            # What an earlier run did is not known here, so Windows is asked, once: a wrong one counts as a bad sign-in
            $r = -1000000
            if ('ShopPcAccount' -as [type]) { $r = [ShopPcAccount]::CheckStored($S.Account, 'DefaultPassword') }
            if ($r -eq 0) {
                Say 'STATE stored sign-in secret: Windows accepts the stored sign-in secret'
            } else {
                $S.SignInBroken = $true
                $why = "Windows does not accept it, error $r"
                if ($r -eq -1) { $why = 'there is none' } elseif ($r -lt 0) { $why = "UNKNOWN, it could not be read ($r)" }
                $which = 'its stored secret'
                if ($S.Password -notlike 'not changed*' -and $S.Secret -like 'not changed*') { $which = 'the OLD secret' }
                Say "WARNING: the automatic sign-in is still ON, with $which ($why). Run signin with the valid password; do not restart the PC before that."
            }
        }
    } catch {
        $complete = $false
        Say "STATE Winlogon: UNKNOWN, could not be read ($(Get-Reason $_)); do not restart the PC"
    }
    return $complete
}

$ok = $false
$code = 1
try {
try {
    Enter-Lock
    $S.Stage = 'reading the input'
    $S.Account = "$([Console]::In.ReadLine())".Trim()
    $S.Mode = "$([Console]::In.ReadLine())".Trim()
    $S.Cur = "$([Console]::In.ReadLine())".Trim()
    $S.New = "$([Console]::In.ReadLine())".Trim()
    if ("$([Console]::In.ReadLine())".Trim() -cne 'END') { $S.Account = $null; Stop-Refused 'the input is incomplete' }
    if ($S.Account -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9._-]{0,19}\z') { $S.Account = $null; Stop-Refused 'the account name is not valid' }
    $modes = @('check', 'signin', 'change', 'change-signin', 'change-unlock', 'change-unlock-signin', 'reset', 'reset-signin')
    if ($modes -cnotcontains $S.Mode) { Stop-Refused 'the mode is not valid' }
    $change = $S.Mode -clike 'change*'
    $reset = $S.Mode -clike 'reset*'
    $signin = $S.Mode -clike '*signin'
    $strict = New-Object Text.UTF8Encoding($false, $true)
    foreach ($which in 'Cur', 'New') {
        if ($S[$which] -ceq '-') { $S[$which] = $null; continue }
        $value = $null
        try { $value = $strict.GetString([Convert]::FromBase64String($S[$which])) }
        catch { $S[$which] = $null; Stop-Refused 'a password did not arrive intact' }
        $S[$which] = $value
        if (-not $value -or $value.Length -gt 127 -or $value -match '[\x00-\x1f\x7f]') { Stop-Refused 'a password is not usable' }
        $value = $null
    }
    $needsCur = $change -or $S.Mode -ceq 'signin'
    if ([bool]$S.Cur -ne $needsCur -or [bool]$S.New -ne ($change -or $reset)) {
        Stop-Refused 'the passwords do not fit the mode'
    }

    $S.Stage = 'loading the Windows functions'
    if (-not ('ShopPcAccount' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class ShopPcAccount {
  [StructLayout(LayoutKind.Sequential)] struct US { public ushort Length; public ushort Max; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct OA { public int Length; public IntPtr Root; public IntPtr Name; public uint Attr; public IntPtr SD; public IntPtr QoS; }
  [StructLayout(LayoutKind.Sequential)] struct Modals0 { public uint MinLen; public uint MaxAge; public uint MinAge; public uint ForceLogoff; public uint History; }
  [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr sys, ref OA oa, uint access, out IntPtr h);
  [DllImport("advapi32.dll")] static extern uint LsaStorePrivateData(IntPtr h, ref US key, ref US data);
  [DllImport("advapi32.dll")] static extern uint LsaRetrievePrivateData(IntPtr h, ref US key, out IntPtr data);
  [DllImport("advapi32.dll")] static extern uint LsaFreeMemory(IntPtr p);
  [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr h);
  [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint s);
  [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool LogonUserW(string u, string d, string p, int t, int prov, out IntPtr tok);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("netapi32.dll", CharSet=CharSet.Unicode)] static extern int NetUserChangePassword(string dom, string user, string oldp, string newp);
  [DllImport("netapi32.dll", CharSet=CharSet.Unicode)] static extern int NetUserModalsGet(string server, int level, out IntPtr buf);
  [DllImport("netapi32.dll", CharSet=CharSet.Unicode)] static extern int NetLocalGroupGetMembers(string server, string group, int level, out IntPtr buf, int max, out int read, out int total, ref IntPtr resume);
  [DllImport("netapi32.dll")] static extern int NetApiBufferFree(IntPtr buf);
  static US Make(string s) { US u = new US(); u.Buffer = Marshal.StringToHGlobalUni(s); u.Length = (ushort)(s.Length*2); u.Max = (ushort)(s.Length*2+2); return u; }
  static uint Open(uint access, out IntPtr h) { OA oa = new OA(); oa.Length = Marshal.SizeOf(typeof(OA)); return LsaOpenPolicy(IntPtr.Zero, ref oa, access, out h); }
  public static int Check(string u, string p) { IntPtr t; if (LogonUserW(u, ".", p, 2, 0, out t)) { CloseHandle(t); return 0; } return Marshal.GetLastWin32Error(); }
  public static int Change(string u, string o, string n) { return NetUserChangePassword(Environment.MachineName, u, o, n); }
  public static int Store(string key, string val) {
    IntPtr h; uint s = Open(0x20, out h); if (s != 0) return LsaNtStatusToWinError(s);
    US k = Make(key), d = Make(val);
    try { s = LsaStorePrivateData(h, ref k, ref d); }
    finally { LsaClose(h); Marshal.ZeroFreeGlobalAllocUnicode(d.Buffer); Marshal.FreeHGlobal(k.Buffer); }
    return s == 0 ? 0 : LsaNtStatusToWinError(s); }
  // 0 = the stored secret is val, -1 = it is another value, else the error
  public static int Matches(string key, string val) {
    IntPtr h, p = IntPtr.Zero; uint s = Open(0x4, out h); if (s != 0) return LsaNtStatusToWinError(s);
    US k = Make(key);
    try { s = LsaRetrievePrivateData(h, ref k, out p); }
    finally { LsaClose(h); Marshal.FreeHGlobal(k.Buffer); }
    if (s != 0) return LsaNtStatusToWinError(s);
    if (p == IntPtr.Zero) return -1;
    US d = (US)Marshal.PtrToStructure(p, typeof(US));
    bool same = d.Length == val.Length * 2;
    for (int i = 0; i < d.Length / 2; i++) {
      if (same && (char)Marshal.ReadInt16(d.Buffer, i * 2) != val[i]) same = false;
      Marshal.WriteInt16(d.Buffer, i * 2, 0); }
    LsaFreeMemory(p);
    return same ? 0 : -1; }
  // Does Windows accept the stored secret as the user's password? 0 = yes, above 0 = LogonUser's error,
  // -1 = there is no secret, below that = minus the LSA error. The value never leaves this method.
  public static int CheckStored(string user, string key) {
    IntPtr h, p = IntPtr.Zero; uint s = Open(0x4, out h); if (s != 0) return -LsaNtStatusToWinError(s);
    US k = Make(key);
    try { s = LsaRetrievePrivateData(h, ref k, out p); }
    finally { LsaClose(h); Marshal.FreeHGlobal(k.Buffer); }
    if (s == 0xC0000034 || (s == 0 && p == IntPtr.Zero)) return -1;
    if (s != 0) return -LsaNtStatusToWinError(s);
    US d = (US)Marshal.PtrToStructure(p, typeof(US));
    string value = d.Length == 0 ? "" : Marshal.PtrToStringUni(d.Buffer, d.Length / 2);
    for (int i = 0; i < d.Length / 2; i++) Marshal.WriteInt16(d.Buffer, i * 2, 0);
    LsaFreeMemory(p);
    return Check(user, value); }
  // The SIDs in the local Administrators group, an orphaned one too (Get-LocalGroupMember fails on it)
  public static string[] AdministratorSids() {
    string group = ((System.Security.Principal.NTAccount)new System.Security.Principal.SecurityIdentifier("S-1-5-32-544")
      .Translate(typeof(System.Security.Principal.NTAccount))).Value;
    group = group.Substring(group.LastIndexOf('\\') + 1);
    IntPtr buf, resume = IntPtr.Zero; int read, total;
    int r = NetLocalGroupGetMembers(null, group, 0, out buf, -1, out read, out total, ref resume);
    if (r != 0) throw new System.ComponentModel.Win32Exception(r);
    string[] sids = new string[read];
    for (int i = 0; i < read; i++)
      sids[i] = new System.Security.Principal.SecurityIdentifier(Marshal.ReadIntPtr(buf, i * IntPtr.Size)).Value;
    NetApiBufferFree(buf);
    return sids; }
  // 4294967295 = no limit, below 0 = minus the error
  public static long MaxPasswordAgeSeconds() {
    IntPtr p; int r = NetUserModalsGet(null, 0, out p); if (r != 0) return -(long)r;
    Modals0 m = (Modals0)Marshal.PtrToStructure(p, typeof(Modals0)); NetApiBufferFree(p);
    return m.MaxAge; }
}
'@
    }

    $S.Stage = 'reading the account and Winlogon'
    $S.Before = Get-LocalUser -Name $S.Account
    $signInState = Get-SignInState (Get-Winlogon)
    if (($change -or $reset) -and -not $signin -and $signInState -ne 'off') {
        $is = 'is on'
        if ($signInState -eq 'possibly') { $is = 'may be on, under a name that is not this computer,' }
        Stop-Refused "the automatic sign-in of this account $is and would keep the old password: use $($S.Mode)-signin"
    }

    if ($needsCur) {
        $S.Stage = 'checking the current password with Windows'
        $r = [ShopPcAccount]::Check($S.Account, $S.Cur)
        if ($r -ne 0) { Stop-Refused "Windows did not accept the current password (error $r)" }
    }

    if ($reset) {
        $S.Stage = 'preparing the new password'
        $secure = New-Object Security.SecureString
        foreach ($c in $S.New.ToCharArray()) { $secure.AppendChar($c) }
        $S.Stage = 'resetting the password'
        $S.Password = 'UNKNOWN (the reset may have taken effect)'
        Set-LocalUser -Name $S.Account -Password $secure
        $S.Password = 'RESET to the new one'
        Say 'password reset'
        $S.Stage = 'checking the new password with Windows'
        $r = [ShopPcAccount]::Check($S.Account, $S.New)
        if ($r -ne 0) { Stop-Failed "the password was reset, but Windows does not accept the new one (error $r)" }
    }

    if ($change) {
        $locked = -not $S.Before.UserMayChangePassword
        if ($locked -and $S.Mode -cnotlike '*-unlock*') {
            Stop-Refused '"User may not change password" is on: change-unlock lifts it, only with the owner''s OK'
        }
        $r = $null
        try {
            if ($locked) {
                $S.Stage = 'lifting "User may not change password"'
                $S.FlagTouched = $true
                Set-LocalUser -Name $S.Account -UserMayChangePassword $true
            }
            $S.Stage = 'changing the password'
            $S.Password = 'UNKNOWN (the change may have taken effect)'
            $r = [ShopPcAccount]::Change($S.Account, $S.Cur, $S.New)
            if ($r -eq 0) {
                $S.Password = 'CHANGED to the new one'
                Say 'password changed'
            }
        } finally {
            if ($S.FlagTouched) {
                try {
                    Set-LocalUser -Name $S.Account -UserMayChangePassword $false
                } catch {
                    if (Test-LastAdministrator $_) {
                        $S.FlagTolerated = $true
                        Say "NOTE: Windows did not put `"User may not change password`" back: it refuses this for an administrator account (1322). $(Get-Reason $_)"
                    } else {
                        $S.FlagProblem = Get-Reason $_
                        Say "`"User may not change password`" could not be put back: $($S.FlagProblem)"
                    }
                }
            }
        }
        if ($r -ne 0) {
            # The error alone does not prove that nothing changed: ask Windows
            $S.Stage = 'checking which password is valid'
            if ([ShopPcAccount]::Check($S.Account, $S.Cur) -eq 0) { $S.Password = 'not changed by this run (Windows still accepts the current one)' }
            Stop-Failed "Windows did not confirm the password change (error $r)"
        }
        $S.Stage = 'checking the new password with Windows'
        $r = [ShopPcAccount]::Check($S.Account, $S.New)
        if ($r -ne 0) { Stop-Failed "the password was changed, but Windows does not accept the new one (error $r)" }
    }

    if ($signin) {
        $key = 'DefaultPassword'
        $S.Stage = 'storing the sign-in secret'
        $S.Unfinished = $true
        $S.Secret = 'UNKNOWN (the store may have taken effect)'
        if ($S.New) { $r = [ShopPcAccount]::Store($key, $S.New) } else { $r = [ShopPcAccount]::Store($key, $S.Cur) }
        if ($r -ne 0) { Stop-Failed "the sign-in secret was not confirmed as stored (error $r)" }
        $S.Stage = 'reading the sign-in secret back'
        $S.Secret = 'UNKNOWN (stored, not read back)'
        if ($S.New) { $r = [ShopPcAccount]::Matches($key, $S.New) } else { $r = [ShopPcAccount]::Matches($key, $S.Cur) }
        if ($r -ne 0) { Stop-Failed "the stored sign-in secret could not be confirmed (result $r)" }
        $S.Secret = 'stored and read back'

        $S.Stage = 'writing Winlogon'
        foreach ($name in 'DefaultPassword', 'AutoLogonCount') {
            # Only "it is not there" is fine; any error of the removal ends the run
            if (@((Get-Item -LiteralPath $W).Property) -contains $name) {
                $S.Stage = "writing Winlogon (removing $name)"
                Remove-ItemProperty -LiteralPath $W -Name $name
            }
        }
        $S.Stage = 'writing Winlogon'
        New-ItemProperty -LiteralPath $W -Name DefaultUserName -Value $S.Account -PropertyType String -Force | Out-Null
        New-ItemProperty -LiteralPath $W -Name DefaultDomainName -Value '.' -PropertyType String -Force | Out-Null
        New-ItemProperty -LiteralPath $W -Name AutoAdminLogon -Value '1' -PropertyType String -Force | Out-Null

        $S.Stage = 'reading Winlogon back'
        $now = Get-Winlogon
        $wrong = @()
        if ($now.Auto -cne '1') { $wrong += 'AutoAdminLogon' }
        if ($now.User -cne $S.Account) { $wrong += 'DefaultUserName' }
        if ($now.Domain -cne '.') { $wrong += 'DefaultDomainName' }
        if ($now.Readable) { $wrong += 'DefaultPassword (readable)' }
        if ($now.Count) { $wrong += 'AutoLogonCount' }
        if ($wrong) { Stop-Failed "not as set: $($wrong -join ', ')" }
        $S.Unfinished = $false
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
    Say 'STATE password: UNKNOWN, another run may be changing it'
    Say 'STATE account, Winlogon: not read'
    Say 'WARNING: do not restart the PC. When the other run has ended, run check: only one that got the lock counts. Compare its PasswordLastSet with the check recorded before the other run; without one the password stays UNKNOWN.'
}
if ($ok -and -not $complete) { $ok = $false; $S.Kind = 'FAILED'; Say 'FAILED, stage: reading the final state' }
if ($ok -and $S.SignInBroken) {
    $ok = $false; $S.Kind = 'FAILED'
    Say 'FAILED, stage: checking the stored sign-in secret (see the WARNING); nothing else failed'
}
if ($ok -and $S.FlagProblem) {
    $ok = $false; $S.Kind = 'FAILED'
    Say "FAILED, stage: putting `"User may not change password`" back: $($S.FlagProblem)"
}
$S.Cur = $null; $S.New = $null
if ($ok) { Say "RESULT: OK $($S.Mode)"; $code = 0 } else { Say "RESULT: $($S.Kind)" }
} finally {
    # Every end comes through here. An error in it makes the exit code 1: after OK the wrapper then says UNKNOWN;
    # after FAILED or REFUSED the code is 1 anyway, and what was reported still holds.
    if ($S.Mutex) { $S.Mutex.ReleaseMutex(); $S.Mutex.Dispose() }
}
exit $code
