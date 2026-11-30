# Shop PC, as the signed-in user: removes the listed apps (for this user only), the plain Edge desktop shortcuts and
# this user's OneDrive (never its folders). App data cannot be restored: the owner's OK for that PC comes first.
# Sent after settings-lib.ps1 by run-settings.sh. ASCII only.
# A call that reaches its 180 s loses its whole answer. The time starts here: no removal starts after 100 s, and the
# OneDrive uninstaller is waited for until 150 s at most, never stopped. A margin, not proof.
$started = Get-Date
$removeNames = @(
    'Microsoft.549981C3F5F10', 'Microsoft.BingWeather', 'Microsoft.GetHelp', 'Microsoft.Getstarted',
    'Microsoft.Microsoft3DViewer', 'Microsoft.MicrosoftSolitaireCollection', 'Microsoft.MixedReality.Portal',
    'Microsoft.SkypeApp', 'Microsoft.Wallet', 'Microsoft.Windows.DevHome', 'Microsoft.WindowsFeedbackHub',
    'Microsoft.WindowsMaps', 'Microsoft.Xbox.TCUI', 'Microsoft.XboxApp', 'Microsoft.XboxGameOverlay',
    'Microsoft.XboxGamingOverlay', 'Microsoft.XboxIdentityProvider', 'Microsoft.XboxSpeechToTextOverlay',
    'Microsoft.YourPhone', 'Microsoft.ZuneMusic', 'Microsoft.ZuneVideo'
)
$keepNames = @(
    'Microsoft.WindowsCalculator', 'Microsoft.Windows.Photos', 'Microsoft.WindowsStore',
    'microsoft.windowscommunicationsapps', 'Microsoft.Office.OneNote', 'Microsoft.MicrosoftStickyNotes',
    'Microsoft.People', 'Microsoft.OutlookForWindows'
)
$shortcutName = 'Microsoft Edge.lnk'
$uninstallPath = 'Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe'
$oneDriveEntry = 'HKCU:\Software\' + $uninstallPath
$accountsKey = 'HKCU:\Software\Microsoft\OneDrive\Accounts'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$late = 'not tried, the run took too long: run it again'
$askOwner = 'so it was not uninstalled: ask the owner'
$taskband = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Taskband'

function Get-Age { ((Get-Date) - $started).TotalSeconds }

function Get-Apps {
    # Whole names only. An empty list is an error: it would make every app look removed.
    $all = @(Get-AppxPackage)
    if (-not $all.Count) { throw 'Windows lists no app packages' }
    foreach ($one in $all) {
        if ($removeNames -contains $one.Name -or $keepNames -contains $one.Name) {
            @{ name = "$($one.Name)"; fullName = "$($one.PackageFullName)"; framework = $one.IsFramework
               nonRemovable = $one.NonRemovable }
        }
    }
}

function Get-FullNames($Apps, [string]$Name) { @($Apps | Where-Object { $_.name -eq $Name } | ForEach-Object { $_.fullName }) }

function Find-Shortcut([string]$Place) {
    # Listed: a folder that cannot be read must be an error, not "gone"
    if ($Place -eq 'user') { $folder = [Environment]::GetFolderPath('DesktopDirectory') }
    else { $folder = [Environment]::GetFolderPath('CommonDesktopDirectory') }
    if (-not $folder) { throw "Windows names no $Place desktop" }
    Get-ChildItem -LiteralPath $folder -Force | Where-Object { $_.Name -eq $shortcutName } | ForEach-Object { $_.FullName }
}

function Get-ShortcutProblem([string]$Path) {
    # -> '' for plain Edge. Anything else can open the shop's app.
    try { $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path) } catch { return 'it could not be read' }
    $edge = @(foreach ($root in 'ProgramFilesX86', 'ProgramFiles') {
        Join-Path ([Environment]::GetFolderPath($root)) 'Microsoft\Edge\Application\msedge.exe'
    })
    if ($edge -notcontains $link.TargetPath) { return 'it opens another program, or is no shortcut' }
    # Read once. A failed read of a COM property is only a $null
    $linkText = $link.Arguments
    if ($null -eq $linkText) { return 'its arguments could not be read' }
    # Each at most once, in either order. No backslash (it can hide a quote) and no % (the shell can expand it)
    $one = '--profile-directory=("[^"\\%]*"|[^\s"\\%]+)'
    $from = '--source-shortcut-location=desktop'
    if ("$linkText" -cnotmatch "^ *($one( +$from)?|$from( +$one)?)? *\z") { return 'it has other arguments' }
    return ''
}

function Get-UserFolder([string]$Name) {
    $path = [Environment]::GetFolderPath($Name, 'DoNotVerify')
    if (-not $path) { throw 'Windows does not name a folder' }
    $path.TrimEnd('\')
}

function Get-OneDriveLeft {
    if (Test-Path -LiteralPath $oneDriveEntry) { 'the uninstall entry' }
    if (Test-Path -LiteralPath ((Get-UserFolder LocalApplicationData) + '\Microsoft\OneDrive\OneDrive.exe')) { 'OneDrive.exe' }
    if (@(Get-Process | Where-Object { $_.ProcessName -eq 'OneDrive' }).Count) { 'the process' }
    if ((Get-RegValue $runKey 'OneDrive').exists) { 'the autostart' }
}

function Get-AccountKeys {
    if (Test-Path -LiteralPath $accountsKey) {
        Get-Item -LiteralPath $accountsKey
        Get-ChildItem -LiteralPath $accountsKey -Recurse
    }
}

function Get-OneDriveFolders {
    @(
        Get-AccountKeys | ForEach-Object { $_.GetValue('UserFolder') }
        foreach ($name in 'OneDrive', 'OneDriveConsumer', 'OneDriveCommercial') { (Get-RegValue HKCU:\Environment $name).value }
        Get-ChildItem -LiteralPath (Get-UserFolder UserProfile) -Directory -Force |
            Where-Object { $_.Name -like 'OneDrive*' } | ForEach-Object { $_.FullName }
    ) | Where-Object { $_ } | ForEach-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') } | Select-Object -Unique
}

function Get-EntryCounts($Paths, $Limit) {
    # -1 = the folder is not there. Past $Limit seconds of the run, it is an error.
    foreach ($path in $Paths) {
        if ((Get-Age) -gt $Limit) { throw 'it takes too long' }
        $count = -1
        if (Test-Path -LiteralPath $path -PathType Container) {
            $count = 0
            foreach ($one in [IO.Directory]::EnumerateFileSystemEntries($path + '\', '*', 'AllDirectories')) {
                $count++
                if ((Get-Age) -gt $Limit) { throw 'it takes too long' }
            }
        }
        @{ path = $path; entries = $count }
    }
}

function Get-OneDriveSetup {
    # -> this user's uninstaller, only when the whole command is the expected one
    $command = Get-RegValue $oneDriveEntry 'UninstallString'
    $base = [regex]::Escape((Get-UserFolder LocalApplicationData) + '\Microsoft\OneDrive\')
    $pattern = '^("?)((?i:' + $base + ')[0-9]+(\.[0-9]+)+\\(?i:OneDriveSetup\.exe))\1 +/uninstall\z'
    if ($command.kind -eq 'String' -and $command.value -cmatch $pattern) { $Matches[2] }
}

function Get-OneDriveProblem {
    # -> why the uninstaller may not run, or nothing. It is printed: never a path or an account.
    foreach ($key in 'HKLM:\SOFTWARE\', 'HKLM:\SOFTWARE\WOW6432Node\') {
        if (Test-Path -LiteralPath ($key + $uninstallPath)) { return 'it is installed for all users, which is never removed' }
    }
    if (-not @(Get-OneDriveLeft).Count) { return }
    foreach ($key in @(Get-AccountKeys)) {
        if ($key.GetValueNames() | Where-Object { 'UserEmail', 'UserCID' -contains $_ }) { return 'an account is or may be signed in' }
    }
    $roots = @(Get-OneDriveFolders)
    foreach ($name in 'DesktopDirectory', 'MyDocuments', 'MyPictures') {
        $path = (Get-UserFolder $name) + '\'
        if ($path -match '\\OneDrive( - [^\\]+)?\\' -or
            @($roots | Where-Object { $path.StartsWith($_ + '\', 'OrdinalIgnoreCase') }).Count) {
            return 'Desktop, Documents or Pictures are inside OneDrive'
        }
    }
    $setup = Get-OneDriveSetup
    if (-not $setup) { return 'its uninstall command is not the expected one' }
    if (-not (Test-Path -LiteralPath $setup -PathType Leaf)) { return 'its uninstaller is not there' }
}

function Get-SignatureProblem($File) {
    $signed = Get-AuthenticodeSignature -LiteralPath $File
    if ($signed.Status -ne 'Valid') { return "the signature of its uninstaller is '$($signed.Status)'" }
    if ($signed.SignerCertificate.GetNameInfo('SimpleName', $false) -cne 'Microsoft Corporation') {
        return 'its uninstaller is signed by somebody else'
    }
}

function Initialize-FileClass {
    if ('ShopPcFile' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.IO; using System.Runtime.InteropServices; using Microsoft.Win32.SafeHandles;
public static class ShopPcFile {
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr a, uint how, uint flags, IntPtr template);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetFileInformationByHandle(SafeFileHandle h, int type, ref byte info, uint size);
  // One handle: nobody can change or replace the file after the check. A link itself is opened, never its target.
  public static bool DeleteIfSame(string path, byte[] wanted) {
    SafeFileHandle h = CreateFileW(path, 0x80010000, 1, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero);
    if (h.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
    using (FileStream s = new FileStream(h, FileAccess.Read)) {
      if (s.Length != wanted.Length) return false;
      byte[] now = new byte[wanted.Length]; int n = 0, r;
      while (n < now.Length && (r = s.Read(now, n, now.Length - n)) > 0) n += r;
      if (n != now.Length) return false;
      for (int i = 0; i < n; i++) if (now[i] != wanted[i]) return false;
      byte delete = 1; // FileDispositionInfo: removed when this handle closes
      if (!SetFileInformationByHandle(h, 4, ref delete, 1)) throw new Win32Exception(Marshal.GetLastWin32Error());
      return true; } }
}
'@
}

if ($ShopMode -cne 'cleanup') { Exit-Unchanged 'choice' 'it must be cleanup' }
if ($ShopText) { Exit-Unchanged 'text' 'cleanup takes none' }

# --- 1. The snapshot: all of it, or nothing is changed ---
try {
    Initialize-FileClass
    $old = @(Get-Apps)
    $shortcuts = @(foreach ($place in 'user', 'public') {
        foreach ($source in @(Find-Shortcut $place)) {
            $bytes = [IO.File]::ReadAllBytes($source)
            $copy = Join-Path (Get-SnapshotFolder) ((Get-NewName 'edge-shortcut') + '.lnk')
            Save-ProtectedFile $copy $bytes $false
            @{ place = $place; source = $source; copy = $copy; problem = (Get-ShortcutProblem $copy) }
        }
    })
    $pinFolder = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
    $pinFiles = @(if (Test-Path -LiteralPath $pinFolder) {
        Get-ChildItem -LiteralPath $pinFolder -Force | ForEach-Object { "$($_.Name)" }
    })
    $pinValues = @(if (Test-Path -LiteralPath $taskband) {
        foreach ($name in (Get-Item -LiteralPath $taskband).GetValueNames()) {
            $value = Get-RegValue $taskband $name
            if ($value.kind -eq 'Binary') { $value.value = [Convert]::ToBase64String($value.value) }
            $value
        }
    })
    $oneDrive = @{ left = @(Get-OneDriveLeft); problem = "$(Get-OneDriveProblem)"; folders = @(); ran = $false
        entry = Get-RegValue $oneDriveEntry 'UninstallString'; autostart = Get-RegValue $runKey 'OneDrive' }
    if ($oneDrive.left.Count -and -not $oneDrive.problem) {
        try { $oneDrive.folders = @(Get-EntryCounts @(Get-OneDriveFolders) 60 | Where-Object { $_.entries -ge 0 }) }
        catch { $oneDrive.problem = "its folders could not be counted ($($_.Exception.GetType().Name))" }
    }
    $snapshot = [ordered]@{
        format = 1
        oneDrive = $oneDrive
        apps = $old  # records, not a restore
        shortcuts = $shortcuts
        taskbar = @{ pinFiles = $pinFiles; values = $pinValues }
    }
    $file = Save-Snapshot 'cleanup' $snapshot
} catch { Exit-Unchanged 'snapshot' $_ }
"snapshot: $file"

# --- 2. Apply ---
foreach ($name in $removeNames) {
    Invoke-Apply "app $name" {
        foreach ($one in @($old | Where-Object { $_.name -eq $name })) {
            # An unknown (null) value is not "no"
            if ($one.framework -isnot [bool] -or $one.framework -or $one.nonRemovable -isnot [bool] -or $one.nonRemovable) {
                throw 'a framework, non-removable or unclear package is never removed'
            }
            if (((Get-Date) - $started).TotalSeconds -gt 100) { throw $late }
            Remove-AppxPackage -Package $one.fullName
        }
    }
}
foreach ($shortcut in $shortcuts) {
    if ($shortcut.problem) { continue }
    Invoke-Apply "Edge desktop shortcut ($($shortcut.place))" {
        if (-not [ShopPcFile]::DeleteIfSame($shortcut.source, [IO.File]::ReadAllBytes($shortcut.copy))) {
            throw 'it is not the file that was copied: it changed, or it is a link'
        }
    }
}
if ($oneDrive.left.Count -and -not $oneDrive.problem) {
    Invoke-Apply 'OneDrive' {
        if ((Get-Age) -gt 100) { throw $late }
        $problem = Get-OneDriveProblem  # again: somebody can have signed in since
        if ($problem) { throw "$problem, $askOwner" }
        $setup = Get-OneDriveSetup
        if (-not $setup) { throw "its uninstall entry changed, $askOwner" }
        # Nobody can change the file until it has started
        $lock = [IO.File]::Open($setup, 'Open', 'Read', 'Read')
        try {
            $problem = Get-SignatureProblem $setup
            if ($problem) { throw "$problem, $askOwner" }
            $oneDrive.ran = $true
            $process = Start-Process -FilePath $setup -ArgumentList '/uninstall' -PassThru
            $null = $process.Handle  # without it, the exit code can be lost
        } finally { $lock.Dispose() }
        if (-not $process.WaitForExit([int][math]::Max(0, (150 - (Get-Age)) * 1000))) {
            throw 'its uninstaller had not ended and was not stopped: wait, then run again'
        }
        $oneDrive.exitCode = 'unknown'
        if ($null -ne $process.ExitCode) { $oneDrive.exitCode = $process.ExitCode }
        for ($i = 0; $i -lt 15 -and (Get-Age) -lt 150 -and @(Get-OneDriveLeft).Count; $i++) { Start-Sleep 2 }
    }
}

# --- 3. Read back, then print ---
$after = @()
$readOk = $false  # the flag: an error's message can be empty
$readError = ''
try {
    $after = @(Get-Apps)
    $readOk = $true
} catch { $readError = "$($_.Exception.GetType().Name): $($_.Exception.Message)" }
foreach ($name in $removeNames) {
    $before = @(Get-FullNames $old $name)
    $left = @(Get-FullNames $after $name)
    $gone = @($before | Where-Object { $left -notcontains $_ })
    $good = "ok app ${name}: it was not installed"
    if ($before.Count) { $good = "removed app ${name}: $($before -join ', ')" }
    Write-Result "app $name" {
        if (-not $readOk) { throw $readError }
        if ($left.Count) {
            "still installed: $($left -join ', ')"
            if ($gone.Count) { "gone: $($gone -join ', ')" }
        } elseif ($applyErrors.ContainsKey("app $name")) { 'it is no longer installed' }
    } $good
}
foreach ($name in $keepNames) {
    $before = @(Get-FullNames $old $name)
    $left = @(Get-FullNames $after $name)
    $good = "ok kept app ${name}: still installed"
    if (-not $before.Count) { $good = "ok kept app ${name}: it was not installed before" }
    Write-Result "kept app $name" {
        if (-not $readOk) { throw $readError }
        if ($before.Count -and -not $left.Count) { 'it was installed before and it is gone' }
    } $good
}
foreach ($place in 'user', 'public') {
    $mine = @($shortcuts | Where-Object { $_.place -eq $place })
    $good = "ok Edge desktop shortcut ($place): it was not there"
    if ($mine.Count) { $good = "removed Edge desktop shortcut ($place), its copy is in the snapshot folder" }
    Write-Result "Edge desktop shortcut ($place)" {
        foreach ($one in $mine) { if ($one.problem) { "$($one.problem), so it was not removed: ask the owner" } }
        if (@(Find-Shortcut $place).Count) { 'it is still there' }
        elseif ($applyErrors.ContainsKey("Edge desktop shortcut ($place)")) { 'it is no longer there' }
    } $good
}
# It can be other than 0 after an uninstall that worked
if ($null -ne $oneDrive.exitCode) { "info: the OneDrive uninstaller ended with exit code $($oneDrive.exitCode) (what is left decides)" }
$good = 'ok OneDrive: it was not installed'
if ($oneDrive.left.Count) { $good = 'removed OneDrive, its folders are still there' }
$before = @($oneDrive.folders | ForEach-Object { $_.entries })
Write-Result 'OneDrive' {
    if ($oneDrive.problem) { "$($oneDrive.problem), $askOwner" }
    $left = @(Get-OneDriveLeft)
    if ($left.Count) { "still there: $($left -join ', ')" }
    elseif ($applyErrors.ContainsKey('OneDrive')) { 'it is gone' }
    if ($oneDrive.ran) {
        $now = @(Get-EntryCounts @($oneDrive.folders | ForEach-Object { $_.path }) 165 | ForEach-Object { $_.entries })
        $oneDrive.now = $now -join ' '
        if ($oneDrive.now -cne ($before -join ' ')) { 'its folders changed' }
    }
} $good
if ($oneDrive.ran) { "info: OneDrive folders: $($before.Count), entries before: $($before -join ' '), after: $($oneDrive.now)" }
'NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail or Outlook): left as they are. Do the manual step; RESULT says nothing about them.'
Exit-WithResult
