# Shop PC, as the signed-in user: removes the listed preinstalled apps (for this user only) and the plain Edge
# desktop shortcuts. Edge, Store and Mail stay installed. Removing an app can delete its data and no snapshot
# brings it back, so it needs the owner's OK for that PC first. It never changes the taskbar pins.
# Sent after settings-lib.ps1 (the contract) by run-settings.sh. ASCII only (Windows PowerShell 5.1).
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
    'Microsoft.People'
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
    # -> '' for plain Edge. Another target, or arguments (they can open the shop's app), is not ours to remove.
    try { $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Path) } catch { return 'it could not be read' }
    $edge = @(foreach ($root in 'ProgramFilesX86', 'ProgramFiles') {
        Join-Path ([Environment]::GetFolderPath($root)) 'Microsoft\Edge\Application\msedge.exe'
    })
    if ($edge -notcontains $link.TargetPath) { return 'it opens another program, or is no shortcut' }
    if ("$($link.Arguments)".Trim() -notmatch '^(--profile-directory=("[^"]*"|[^\s"]+))?\z') { return 'it has arguments' }
    return ''
}

if ($ShopMode -cne 'cleanup') { Exit-Unchanged 'choice' 'it must be cleanup' }
if ($ShopText) { Exit-Unchanged 'text' 'cleanup takes none' }

# --- 1. The snapshot and the copies: all of it, or nothing is changed ---
try {
    $old = @(Get-Apps)
    $shortcuts = @(foreach ($place in 'user', 'public') {
        foreach ($source in @(Find-Shortcut $place)) {
            $bytes = [IO.File]::ReadAllBytes($source)
            $copy = Join-Path (Get-SnapshotFolder) ((Get-NewName 'edge-shortcut') + '.lnk')
            Save-ProtectedFile $copy $bytes $false
            # The protected copy is what is checked, so a file that is swapped meanwhile is never the one removed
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
$started = Get-Date
foreach ($name in $removeNames) {
    Invoke-Apply "app $name" {
        foreach ($one in @($old | Where-Object { $_.name -eq $name })) {
            # An unknown (null) value is not "no"
            if ($one.framework -isnot [bool] -or $one.framework -or $one.nonRemovable -isnot [bool] -or $one.nonRemovable) {
                throw 'a framework or non-removable package (or one that does not say) is never removed'
            }
            # A call that runs out of time (180 s) loses its whole answer
            if (((Get-Date) - $started).TotalSeconds -gt 100) { throw 'not tried, the run took too long: run it again' }
            Remove-AppxPackage -Package $one.fullName
        }
    }
}
foreach ($shortcut in $shortcuts) {
    if ($shortcut.problem) { continue }
    Invoke-Apply "Edge desktop shortcut ($($shortcut.place))" {
        $now = [Convert]::ToBase64String([IO.File]::ReadAllBytes($shortcut.source))
        if ($now -cne [Convert]::ToBase64String([IO.File]::ReadAllBytes($shortcut.copy))) { throw 'it changed after its copy was made' }
        Remove-Item -LiteralPath $shortcut.source -Force
    }
}

# --- 3. Read back, then print ---
$after = @()
$readProblem = ''
try { $after = @(Get-Apps) } catch { $readProblem = "$($_.Exception.Message)" }
foreach ($name in $removeNames) {
    $before = @(Get-FullNames $old $name)
    $left = @(Get-FullNames $after $name)
    $gone = @($before | Where-Object { $left -notcontains $_ })
    $good = "ok app ${name}: it was not installed"
    if ($before.Count) { $good = "removed app ${name}: $($before -join ', ')" }
    Write-Result "app $name" {
        if ($readProblem) { throw $readProblem }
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
        if ($readProblem) { throw $readProblem }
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
'NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail): left as they are. No supported way to unpin them can be checked. Do the manual step; the RESULT line says nothing about them.'
Exit-WithResult
