# The contract of the shop PC settings scripts: run-settings.sh sends this file, then one of them.
# 1. The script saves the old values (and which ones were absent) to a new file in
#    %ProgramData%\remoteos-shop-pc-snapshots, a protected folder. If that fails, nothing is changed.
# 2. It applies every setting. One that fails does not stop the others.
# 3. It reads every setting back, and only then prints its line. Any problem = a FAILED line and exit 1.
# ASCII only (Windows PowerShell 5.1).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$failed = New-Object System.Collections.ArrayList
$applyErrors = @{}
$seen = 0
$made = New-Object System.Collections.ArrayList  # the files this run made: see Exit-Unchanged
$folders = New-Object System.Collections.ArrayList  # open handles: see Get-ProtectedFolder
$times = @([Diagnostics.Process]::GetCurrentProcess().StartTime, [DateTime]::Now)

function Get-RegValue([string]$Path, [string]$Name) {
    # -> exists, kind, value (not expanded); an unreadable key is an error, only a missing one is "absent"
    $found = @{ path = $Path; name = $Name; keyExists = $false; exists = $false; kind = $null; value = $null }
    if (Test-Path -LiteralPath $Path) {
        $key = Get-Item -LiteralPath $Path
        $found.keyExists = $true
        if (@($key.GetValueNames()) -contains $Name) {
            $found.exists = $true
            $found.kind = "$($key.GetValueKind($Name))"
            $found.value = $key.GetValue($Name, $null, 'DoNotExpandEnvironmentNames')
        }
    }
    return $found
}

function Initialize-FolderClass {
    if ('ShopPcFolder' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.Runtime.InteropServices; using Microsoft.Win32.SafeHandles;
public static class ShopPcFolder {
  [StructLayout(LayoutKind.Sequential)] struct Attr { public int Length; public IntPtr Descriptor; public int Inherit; }
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool CreateDirectoryW(string path, ref Attr a);
  [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool ConvertStringSecurityDescriptorToSecurityDescriptorW(string sddl, uint revision, out IntPtr sd, IntPtr size);
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr a, uint how, uint flags, IntPtr template);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool GetFileInformationByHandle(SafeFileHandle h, [Out] byte[] info);
  [DllImport("advapi32.dll")] static extern int GetSecurityInfo(SafeFileHandle h, int type, uint what, IntPtr o, IntPtr g, IntPtr d, IntPtr s, out IntPtr sd);
  [DllImport("advapi32.dll")] static extern int GetSecurityDescriptorLength(IntPtr sd);
  [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr p);
  // Makes the folder with its rights in one call; a path that is already there (183) is left as it is
  public static void Create(string path, string sddl) {
    Attr a = new Attr(); a.Length = Marshal.SizeOf(a);
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, out a.Descriptor, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
    bool made = CreateDirectoryW(path, ref a); int error = Marshal.GetLastWin32Error();
    LocalFree(a.Descriptor);
    if (!made && error != 183) throw new Win32Exception(error); }
  // The path itself, never a link's target. While it is open, nobody can rename, delete or replace it
  public static SafeFileHandle Open(string path) {
    SafeFileHandle h = CreateFileW(path, 0x20081, 3, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
    return h; }
  public static int Attributes(SafeFileHandle h) {
    byte[] info = new byte[52]; if (!GetFileInformationByHandle(h, info)) throw new Win32Exception(Marshal.GetLastWin32Error());
    return BitConverter.ToInt32(info, 0); }
  public static byte[] Security(SafeFileHandle h) {
    IntPtr sd; int r = GetSecurityInfo(h, 1, 5, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, out sd);
    if (r != 0) throw new Win32Exception(r);
    byte[] bytes = new byte[GetSecurityDescriptorLength(sd)]; Marshal.Copy(sd, bytes, 0, bytes.Length); LocalFree(sd);
    return bytes; }
}
'@
}

function Get-RightsProblem($Security, [bool]$UsersRead) {
    # -> nothing when only Administrators and SYSTEM own it and have rights ($UsersRead: Users can read), none inherited
    $sid = [Security.Principal.SecurityIdentifier]
    $admins = 'S-1-5-18', 'S-1-5-32-544'
    $read = [int64][Security.AccessControl.FileSystemRights]'ReadAndExecute, Synchronize'
    $readable = $false
    if ($admins -notcontains $Security.GetOwner($sid).Value) { 'another account owns it' }
    if (-not $Security.AreAccessRulesProtected) { 'it inherits rights' }
    foreach ($rule in $Security.GetAccessRules($true, $true, $sid)) {
        $who = $rule.IdentityReference.Value
        if ($rule.AccessControlType -ne 'Allow' -or $admins -contains $who) { continue }
        if (-not $UsersRead -or $who -ne 'S-1-5-32-545' -or ([int64]$rule.FileSystemRights -band -bnot $read) -ne 0) {
            "$who has the rights $($rule.FileSystemRights)"
        } else { $readable = $true }
    }
    if ($UsersRead -and -not $readable) { 'Users cannot read it' }
}

function Get-ProtectedFolder([string]$Name, [bool]$UsersRead) {
    # -> the path of %ProgramData%\$Name. Any account may create a folder there, so it is made with its rights in one
    # call or must have them. Never taken over: an older handle keeps its rights. Our handle stays open.
    Initialize-FolderClass
    $path = Join-Path $env:ProgramData $Name
    $sddl = 'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'
    if ($UsersRead) { $sddl += '(A;OICI;0x1200a9;;;BU)' }
    try {
        [ShopPcFolder]::Create($path, $sddl)
        $handle = [ShopPcFolder]::Open($path)
        [void]$folders.Add($handle)
        $attributes = [ShopPcFolder]::Attributes($handle)
        $problem = @()
        if ($attributes -band 0x400) { $problem += 'it is a link' }
        elseif (-not ($attributes -band 0x10)) { $problem += 'it is not a folder' }
        else {
            $security = New-Object Security.AccessControl.DirectorySecurity
            $security.SetSecurityDescriptorBinaryForm([ShopPcFolder]::Security($handle))
            $problem += @(Get-RightsProblem $security $UsersRead)
        }
    } catch { $problem = @("$($_.Exception.GetBaseException().Message)") }
    if ($problem.Count) {
        throw "$path cannot be used ($($problem -join ', ')). It is left as it is: do not delete or trust it, tell the owner"
    }
    return $path
}

function Save-ProtectedFile([string]$Path, [byte[]]$Bytes, [bool]$UsersRead) {
    # A new file, never over another one, that must read back the same. An owner can change rights: it is set too.
    $sddl = 'O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)'
    if ($UsersRead) { $sddl += '(A;;0x1200a9;;;BU)' }
    $security = New-Object Security.AccessControl.FileSecurity
    $security.SetSecurityDescriptorSddlForm($sddl)
    $stream = New-Object IO.FileStream($Path, [IO.FileMode]::CreateNew, [Security.AccessControl.FileSystemRights]::Write,
        [IO.FileShare]::None, 4096, [IO.FileOptions]::None, $security)
    [void]$made.Add($Path)
    try {
        $stream.Write($Bytes, 0, $Bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) -cne [Convert]::ToBase64String($Bytes)) {
        throw "$Path reads back differently"
    }
}

function Get-NewName([string]$Prefix) {
    return "$Prefix-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 6)
}

function Get-SnapshotFolder { Get-ProtectedFolder 'remoteos-shop-pc-snapshots' $false }

function Save-Snapshot([string]$Prefix, $Data) {
    $file = Join-Path (Get-SnapshotFolder) ((Get-NewName $Prefix) + '.json')
    # Kept here: a call that runs out of time loses its output
    $Data.times = @($times + [DateTime]::Now | ForEach-Object { "$_" })
    Save-ProtectedFile $file ([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Data -Depth 6))) $false
    return $file
}

function Exit-Unchanged([string]$Stage, $Reason) {
    # Only before the first change. It removes the files this run made (never another one, and no folder).
    $text = "$Reason"
    if ($Reason -is [System.Management.Automation.ErrorRecord]) { $text = "$($Reason.Exception.Message)" }
    foreach ($file in $made) {
        try { [IO.File]::Delete($file) } catch { "left behind: $file ($($_.Exception.GetBaseException().Message))" }
    }
    "FAILED ${Stage}: $(($text -replace '\s+', ' ').Trim()); no setting was changed"
    "RESULT: FAILED (1): $Stage"
    exit 1
}

# These two run a script block that reads the caller's $name, $item...: no parameter may have such a name
function Invoke-Apply([string]$Label, [scriptblock]$Work) {
    # Keeps an error for the read-back's line; the other settings are still applied
    try { & $Work | Out-Null } catch { $applyErrors[$Label] = "$($_.Exception.GetType().Name): $($_.Exception.Message)" }
}

function Write-Result([string]$Label, [scriptblock]$Check, [string]$GoodLine) {
    # $Check -> nothing when the setting is as wanted, else what is there instead
    $problem = @()
    if ($applyErrors.ContainsKey($Label)) { $problem += $applyErrors[$Label] }
    try { $problem += @(& $Check) } catch { $problem += "could not be read back: $($_.Exception.Message)" }
    if ($problem.Count) {
        $text = (($problem -join '; ') -replace '\s+', ' ').Trim()
        "FAILED ${Label}: $text"
        [void]$failed.Add($Label)
    } else {
        if ($GoodLine) { $GoodLine } else { "ok $Label" }
        $script:seen++
    }
}

# Registry settings: @(path, name, value[, kind]), DWord when no kind is given
function Set-RegValues($Items) {
    foreach ($item in $Items) {
        $kind = 'DWord'
        if ($item.Count -gt 3) { $kind = $item[3] }
        Invoke-Apply "$($item[0]) $($item[1])" {
            if (-not (Test-Path -LiteralPath $item[0])) { New-Item -Path $item[0] -Force }
            New-ItemProperty -LiteralPath $item[0] -Name $item[1] -Value $item[2] -PropertyType $kind -Force
        }
    }
}

function Write-RegResults($Items) {
    foreach ($item in $Items) {
        $kind = 'DWord'
        if ($item.Count -gt 3) { $kind = $item[3] }
        Write-Result "$($item[0]) $($item[1])" {
            $now = Get-RegValue $item[0] $item[1]
            if (-not $now.exists) { 'it is absent' }
            elseif ($now.kind -ne $kind -or $now.value -cne $item[2]) { "it is $($now.value) ($($now.kind))" }
        }
    }
}

function Restart-Explorer {
    Invoke-Apply 'explorer' {
        if (Get-Process -Name explorer -ErrorAction SilentlyContinue) { Stop-Process -Name explorer -Force }
        Start-Sleep 6
        if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue)) { Start-Process explorer }
        Start-Sleep 10
    }
}

function Write-ExplorerResult {
    Write-Result 'explorer' { if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue)) { 'it is not running' } }
}

function Exit-WithResult {
    if ($failed.Count) { "RESULT: FAILED ($($failed.Count)): $($failed -join ', ')"; exit 1 }
    "RESULT: OK, $seen settings read back"
    exit 0
}

# Tasks only through COM, never the cmdlets (#148). An error in a COM property is only a $null
function Get-TaskValue($From, $Name) {
    $value = $From.$Name
    if ($null -eq $value) { throw "got no $Name" }
    $value
}

function Get-TaskItems($List) {
    $count = Get-TaskValue $List 'Count'
    for ($i = 1; $i -le $count; $i++) {
        $item = $List.Item($i)
        if ($null -eq $item) { throw "got no item $i" }
        $item
    }
}

function Get-TaskRoot {
    $service = New-Object -ComObject Schedule.Service
    [void]$service.Connect()
    $service.GetFolder('\')
}

function Get-FolderTasks($Folder) {
    $script:at = $Folder.Path
    $list = $Folder.GetTasks(1)  # also hidden ones
    foreach ($task in Get-TaskItems $list) {
        $name = Get-TaskValue $task 'Name'
        if ($name -like 'OneDrive*') {
            @{ name = $name; path = Get-TaskValue $task 'Path'
               enabled = Get-TaskValue $task 'Enabled'; state = Get-TaskValue $task 'State' }
        }
    }
    $list = $Folder.GetFolders(0)
    foreach ($one in Get-TaskItems $list) { Get-FolderTasks $one }
}

function Get-OneDriveTasks {
    $script:at = 'connecting'
    try { Get-FolderTasks (Get-TaskRoot) }
    catch { throw "the scheduled tasks could not be read ($at): $($_.Exception.GetType().Name): $($_.Exception.Message)" }
}
