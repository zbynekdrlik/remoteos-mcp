# Shop PC, as the signed-in user: removes the listed preinstalled apps (for this user only) and the plain Edge
# desktop shortcuts. Edge, Store, Mail and the new Outlook stay installed. Removing an app can delete its data and
# no snapshot brings it back, so it needs the owner's OK for that PC first. It never changes the taskbar pins.
# Sent after settings-lib.ps1 (the contract) by run-settings.sh. ASCII only (Windows PowerShell 5.1).
# The whole call has 180 s, and one that runs out loses its whole answer. So the time starts here, before the
# package list (it can be slow), and no removal starts after 100 s: 80 s are left for one that has started,
# and for the read-back. That is a margin, not proof.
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
$taskband = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Taskband'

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
    # -> its path, or nothing. The folder is listed: one that cannot be read must be an error, not "gone".
    if ($Place -eq 'user') { $folder = [Environment]::GetFolderPath('DesktopDirectory') }
    else { $folder = [Environment]::GetFolderPath('CommonDesktopDirectory') }
    if (-not $folder) { throw "Windows names no $Place desktop" }
    Get-ChildItem -LiteralPath $folder -Force | Where-Object { $_.Name -eq $shortcutName } | ForEach-Object { $_.FullName }
}

function Get-ShortcutProblem([string]$Path) {
    # -> '' for plain Edge. Another target, or other arguments (they can open the shop's app), is not ours to remove.
    try { $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path) } catch { return 'it could not be read' }
    $edge = @(foreach ($root in 'ProgramFilesX86', 'ProgramFiles') {
        Join-Path ([Environment]::GetFolderPath($root)) 'Microsoft\Edge\Application\msedge.exe'
    })
    if ($edge -notcontains $link.TargetPath) { return 'it opens another program, or is no shortcut' }
    # A failed read of a COM property is only a $null, not "no arguments". Read once: what is checked is what was read.
    $linkText = $link.Arguments
    if ($null -eq $linkText) { return 'its arguments could not be read' }
    # Each of these at most once, in either order, and nothing else. No backslash: Windows reads \" as part of a value.
    # No %: the shell can expand %NAME% to something else when the shortcut is opened.
    $one = '--profile-directory=("[^"\\%]*"|[^\s"\\%]+)'
    $from = '--source-shortcut-location=desktop'
    if ("$linkText" -cnotmatch "^ *($one( +$from)?|$from( +$one)?)? *\z") { return 'it has other arguments' }
    return ''
}

function Initialize-FileClass {
    if ('ShopPcFile' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.IO; using System.Runtime.InteropServices; using Microsoft.Win32.SafeHandles;
public static class ShopPcFile {
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr a, uint how, uint flags, IntPtr template);
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool SetFileInformationByHandle(SafeFileHandle h, int type, ref byte info, uint size);
  // One handle for the check and the removal (GENERIC_READ and DELETE, others may only read): nobody can change, rename
  // or replace the file in between. A link itself is opened, never its target. false = other content, nothing removed.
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

# --- 1. The snapshot and the copies: all of it, or nothing is changed ---
try {
    Initialize-FileClass
    $old = @(Get-Apps)
    $shortcuts = @(foreach ($place in 'user', 'public') {
        foreach ($source in @(Find-Shortcut $place)) {
            $bytes = [IO.File]::ReadAllBytes($source)
            $copy = Join-Path (Get-SnapshotFolder) ((Get-NewName 'edge-shortcut') + '.lnk')
            Save-ProtectedFile $copy $bytes $false
            # The protected copy is what is checked; DeleteIfSame then compares the file with it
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
    $snapshot = [ordered]@{
        format = 1
        apps = $old  # a record: an app comes back only from the Store, and its data does not
        shortcuts = $shortcuts
        taskbar = @{ pinFiles = $pinFiles; values = $pinValues }  # a record from before the manual step, not a restore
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
                throw 'a framework or non-removable package (or one that does not say) is never removed'
            }
            if (((Get-Date) - $started).TotalSeconds -gt 100) { throw 'not tried, the run took too long: run it again' }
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
'NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail or Outlook): left as they are. No supported way to unpin them can be checked. Do the manual step; the RESULT line says nothing about them.'
Exit-WithResult
