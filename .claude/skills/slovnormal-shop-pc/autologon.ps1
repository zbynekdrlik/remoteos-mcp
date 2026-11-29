# Automatic sign-in as adminusr, with an optional password change first. Sent over SSH by set-autologon.sh.
# stdin line 1 was this script (the bootstrap read it); then line 2 = the current password and line 3 = the
# new one or "-" for no change, both base64 (UTF-8); line 4 = "unlock", "reset" or "-".
# "reset" (line 2 = "-") sets the new password without the current one. The current password is checked with Windows first: a
# wrong one changes nothing. The change is the user's own old->new change, not an admin reset, so data
# protected by the password (saved Chrome/Edge passwords) survives. The password is stored as the LSA
# secret DefaultPassword, never as readable text in the registry.
$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$line = [Console]::In.ReadLine().Trim()
$cur = $null
if ($line -ne '-') { $cur = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) }
$line = [Console]::In.ReadLine().Trim()
$new = $null
if ($line -ne '-') { $new = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) }
$mode = [Console]::In.ReadLine().Trim()
$unlock = $mode -eq 'unlock'
$reset = $mode -eq 'reset'
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class AL {
  [StructLayout(LayoutKind.Sequential)] struct US { public ushort Length; public ushort Max; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct OA { public int Length; public IntPtr Root; public IntPtr Name; public uint Attr; public IntPtr SD; public IntPtr QoS; }
  [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr sys, ref OA oa, uint access, out IntPtr h);
  [DllImport("advapi32.dll")] static extern uint LsaStorePrivateData(IntPtr h, ref US key, ref US data);
  [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr h);
  [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint s);
  [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool LogonUserW(string u, string d, string p, int t, int prov, out IntPtr tok);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [DllImport("netapi32.dll", CharSet=CharSet.Unicode)] static extern int NetUserChangePassword(string dom, string user, string oldp, string newp);
  static US Make(string s) { US u = new US(); u.Buffer = Marshal.StringToHGlobalUni(s); u.Length = (ushort)(s.Length*2); u.Max = (ushort)(s.Length*2+2); return u; }
  public static int Check(string u, string p) { IntPtr t; if (LogonUserW(u, ".", p, 2, 0, out t)) { CloseHandle(t); return 0; } return Marshal.GetLastWin32Error(); }
  public static int Change(string u, string o, string n) { return NetUserChangePassword(Environment.MachineName, u, o, n); }
  public static int Store(string key, string val) {
    OA oa = new OA(); oa.Length = Marshal.SizeOf(typeof(OA)); IntPtr h;
    uint s = LsaOpenPolicy(IntPtr.Zero, ref oa, 0x00000020, out h); if (s != 0) return LsaNtStatusToWinError(s);
    US k = Make(key), d = Make(val); s = LsaStorePrivateData(h, ref k, ref d); LsaClose(h);
    Marshal.ZeroFreeGlobalAllocUnicode(d.Buffer); Marshal.FreeHGlobal(k.Buffer);
    return s == 0 ? 0 : LsaNtStatusToWinError(s); }
}
'@
if ($reset -and ($cur -or -not $new)) { 'REFUSED: reset takes only a new password; nothing was changed'; exit 1 }
if (-not $reset -and -not $cur) { 'REFUSED: no current password; nothing was changed'; exit 1 }
if ($reset) {
    # Administrator reset: the owner's OK for that PC. Saved Chrome/Edge passwords and sign-ins may be lost.
    Set-LocalUser adminusr -Password (ConvertTo-SecureString $new -AsPlainText -Force)
    'password reset'
    $c = [AL]::Check('adminusr', $new)
    if ($c -ne 0) { "FAILED: the password was reset, but Windows does not accept the new one (error $c); automatic sign-in was not set"; exit 1 }
    $cur = $new; $new = $null
}
$c = [AL]::Check('adminusr', $cur)
if ($c -ne 0) { "REFUSED: Windows did not accept the current password of adminusr (error $c); nothing was changed"; exit 1 }
$pw = $cur
if ($new) {
    # "User may not change password" (set on these PCs) makes the change fail with error 5. Windows refuses to
    # turn it back on while adminusr is the only enabled administrator (error 1322), so lifting it can be
    # permanent: it is lifted only with "unlock" (stdin line 4), the owner's OK for that PC.
    $locked = -not (Get-LocalUser adminusr).UserMayChangePassword
    if ($locked -and -not $unlock) { 'REFUSED: "User may not change password" is on and "unlock" was not given; nothing was changed'; exit 1 }
    if ($locked) { Set-LocalUser adminusr -UserMayChangePassword $true }
    $r = [AL]::Change('adminusr', $cur, $new)
    if ($locked) {
        try { Set-LocalUser adminusr -UserMayChangePassword $false } catch { "NOTE: the setting could not be put back: $_" }
        "user may change password: $((Get-LocalUser adminusr).UserMayChangePassword) (before: False)"
    }
    if ($r -ne 0) { "REFUSED: Windows did not change the password (error $r); the password is the old one"; exit 1 }
    'password changed'
    $c = [AL]::Check('adminusr', $new)
    if ($c -ne 0) { "FAILED: the password was changed, but Windows does not accept the new one (error $c); automatic sign-in was not set"; exit 1 }
    $pw = $new
}
$r = [AL]::Store('DefaultPassword', $pw)
$cur = $null; $new = $null; $pw = $null
if ($r -ne 0) { "FAILED: storing the secret, error $r; automatic sign-in was not set"; exit 1 }
$w = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Remove-ItemProperty $w -Name DefaultPassword -ErrorAction SilentlyContinue
Remove-ItemProperty $w -Name AutoLogonCount -ErrorAction SilentlyContinue
New-ItemProperty $w -Name DefaultUserName -Value adminusr -PropertyType String -Force | Out-Null
New-ItemProperty $w -Name DefaultDomainName -Value '.' -PropertyType String -Force | Out-Null
New-ItemProperty $w -Name AutoAdminLogon -Value '1' -PropertyType String -Force | Out-Null
$p = Get-ItemProperty $w
"autologon=$($p.AutoAdminLogon) user=$($p.DefaultUserName) domain=$($p.DefaultDomainName) readable password in registry=$([bool]$p.DefaultPassword)"
"password last set: $((Get-LocalUser adminusr).PasswordLastSet)"
