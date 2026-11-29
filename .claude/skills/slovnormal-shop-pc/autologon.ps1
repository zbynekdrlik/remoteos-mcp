# Automatic sign-in as adminusr. Reads ONE line on stdin: the password, base64 (UTF-8). Checks it with
# Windows first (a wrong one changes nothing), then stores it as the LSA secret DefaultPassword, never as
# readable text in the registry. Run through set-autologon.sh (elevated, over SSH).
$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$pw=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadLine().Trim()))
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
  static US Make(string s) { US u = new US(); u.Buffer = Marshal.StringToHGlobalUni(s); u.Length = (ushort)(s.Length*2); u.Max = (ushort)(s.Length*2+2); return u; }
  public static int Check(string u, string p) { IntPtr t; if (LogonUserW(u, ".", p, 2, 0, out t)) { CloseHandle(t); return 0; } return Marshal.GetLastWin32Error(); }
  public static int Store(string key, string val) {
    OA oa = new OA(); oa.Length = Marshal.SizeOf(typeof(OA)); IntPtr h;
    uint s = LsaOpenPolicy(IntPtr.Zero, ref oa, 0x00000020, out h); if (s != 0) return LsaNtStatusToWinError(s);
    US k = Make(key), d = Make(val); s = LsaStorePrivateData(h, ref k, ref d); LsaClose(h);
    Marshal.ZeroFreeGlobalAllocUnicode(d.Buffer); Marshal.FreeHGlobal(k.Buffer);
    return s == 0 ? 0 : LsaNtStatusToWinError(s); }
}
'@
$c=[AL]::Check('adminusr',$pw); if($c -ne 0){ "REFUSED: Windows did not accept this password for adminusr (error $c); nothing was changed"; exit 1 }
$r=[AL]::Store('DefaultPassword',$pw); $pw=$null; if($r -ne 0){ "FAILED: storing the secret, error $r"; exit 1 }
$w='HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Remove-ItemProperty $w -Name DefaultPassword -EA SilentlyContinue; Remove-ItemProperty $w -Name AutoLogonCount -EA SilentlyContinue
New-ItemProperty $w -Name DefaultUserName -Value adminusr -PropertyType String -Force | Out-Null
New-ItemProperty $w -Name DefaultDomainName -Value '.' -PropertyType String -Force | Out-Null
New-ItemProperty $w -Name AutoAdminLogon -Value '1' -PropertyType String -Force | Out-Null
$p=Get-ItemProperty $w; "autologon=$($p.AutoAdminLogon) user=$($p.DefaultUserName) domain=$($p.DefaultDomainName) readable password in registry=$([bool]$p.DefaultPassword)"
