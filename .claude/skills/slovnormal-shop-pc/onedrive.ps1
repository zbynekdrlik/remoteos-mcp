# Shop PC, as the signed-in user: uninstalls this user's OneDrive with its own signed uninstaller. It needs its own OK
# from the owner for that PC. OneDrive's folders are never touched. Sent after settings-lib.ps1 (the contract) by
# run-settings.sh. ASCII only (Windows PowerShell 5.1).
# The call has 180 s. When they run out, Shell ends this script and what it started, the uninstaller too. So
# these limits leave time for Python's start, the read-back and the end. If the script ends normally, an uninstaller
# that still runs goes on. They are seconds since PowerShell started:
$latestStart = 60  # the uninstaller is not started later
$latestEnd = 120  # it is not waited for any longer
$latestCount = 150  # the last count of the folders
# The first snapshot counts until a run ends with OK (then it gets a .done file): every later run compares with it.
# A difference is never cleared (.changed). A run that is refused saves nothing.
$uninstallPath = 'Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe'
$entryKey = 'HKCU:\Software\' + $uninstallPath
$accountsKey = 'HKCU:\Software\Microsoft\OneDrive\Accounts'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$late = 'not tried, the run took too long: run it again'
$exitCode = $null

function Get-Age { ([DateTime]::Now - $times[0]).TotalSeconds }

function Get-UserFolder([string]$Name) {
    $path = [Environment]::GetFolderPath($Name, 'DoNotVerify')
    if (-not $path) { throw 'Windows does not name one of the folders' }
    return $path
}

function Get-PathAttributes([string]$Path) {
    # -> nothing only when it is not there; any other error is an error
    try { return [int][IO.File]::GetAttributes($Path) }
    catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] { return }
}

function Get-RealPath([string]$Path) {
    # A short name or a link could hide that a folder is inside OneDrive
    if ($Path -notmatch '^([A-Za-z]:\\|\\\\)') { throw 'a folder does not have its full name' }
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if ($full -match '~[0-9]') { throw 'a folder does not have its full name' }
    for ($at = $full; $at; $at = [IO.Path]::GetDirectoryName($at)) {
        if ((Get-PathAttributes $at) -band 0x400) { throw 'a folder is a link' }
    }
    return $full
}

function Get-OneDriveProcesses {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    foreach ($one in @(Get-CimInstance Win32_Process -Filter "Name='OneDrive.exe' OR Name='OneDriveSetup.exe'")) {
        if ($one.Name -eq 'OneDriveSetup.exe') { 'OneDriveSetup.exe'; continue }  # of any user
        $owner = (Invoke-CimMethod -InputObject $one -MethodName GetOwnerSid).Sid
        if (-not $owner) { 'a process of an unknown user' } elseif ($owner -eq $me) { 'the process' }
    }
}

function Get-OneDriveLeft {
    # -> what is still there for this user (nothing = it is gone)
    if (Test-Path -LiteralPath $entryKey) { 'the uninstall entry' }
    $program = (Get-UserFolder 'LocalApplicationData') + '\Microsoft\OneDrive\OneDrive.exe'
    if ($null -ne (Get-PathAttributes $program)) { 'OneDrive.exe' }
    if ((Get-RegValue $runKey 'OneDrive').exists) { 'the autostart' }
    Get-OneDriveProcesses
}

function Get-AccountKeys {
    if (Test-Path -LiteralPath $accountsKey) {
        Get-Item -LiteralPath $accountsKey
        Get-ChildItem -LiteralPath $accountsKey -Recurse
    }
}

function Get-OneDriveFolders {
    # -> the folders that the accounts, the user's environment or their name say are OneDrive's
    $found = @(
        foreach ($key in @(Get-AccountKeys)) { $key.GetValue('UserFolder') }
        foreach ($name in 'OneDrive', 'OneDriveConsumer', 'OneDriveCommercial') { (Get-RegValue 'HKCU:\Environment' $name).value }
        Get-ChildItem -LiteralPath (Get-UserFolder 'UserProfile') -Directory -Force |
            Where-Object { $_.Name -like 'OneDrive*' } | ForEach-Object { $_.FullName }
    )
    $found | Where-Object { $_ } | ForEach-Object { Get-RealPath ([Environment]::ExpandEnvironmentVariables($_)) } |
        Select-Object -Unique
}

function Get-EntryCount([string]$Path, [int]$Limit) {
    # -> its number of files and folders, -1 = it is not there. A link inside counts as one entry and is not followed.
    if ((Get-Age) -gt $Limit) { throw $late }
    $bits = Get-PathAttributes $Path
    if ($null -eq $bits) { return -1 }
    if ($bits -band 0x400) { throw 'a folder is a link' }
    $count = 0
    $todo = New-Object 'Collections.Generic.Stack[string]'
    $todo.Push($Path)
    while ($todo.Count) {
        $folder = New-Object IO.DirectoryInfo ($todo.Pop() + '\')
        foreach ($one in $folder.EnumerateFileSystemInfos()) {
            if ((Get-Age) -gt $Limit) { throw $late }
            $count++
            if (([int]$one.Attributes -band 0x410) -eq 0x10) { $todo.Push($one.FullName) }  # a folder and no link
        }
    }
    return $count
}

function Get-OneDriveSetup {
    # -> this user's uninstaller, only when the whole command is the expected one (spaces at its end are fine)
    $command = Get-RegValue $entryKey 'UninstallString'
    $base = [regex]::Escape((Get-UserFolder 'LocalApplicationData').TrimEnd('\') + '\Microsoft\OneDrive\')
    $pattern = '^("?)((?i:' + $base + ')[0-9]+(\.[0-9]+)+\\(?i:OneDriveSetup\.exe))\1 +/uninstall *\z'
    if ($command.kind -ne 'String' -or $command.value -cnotmatch $pattern) {
        throw 'its uninstall command is not the expected one'
    }
    $setup = $Matches[2]
    if ($null -eq (Get-PathAttributes $setup)) { throw 'its uninstaller is not there' }
    [void](Get-RealPath $setup)
    return $setup
}

function Get-SignatureProblem([string]$File) {
    $signed = Get-AuthenticodeSignature -LiteralPath $File
    if ("$($signed.Status)" -ne 'Valid') { return "the signature of its uninstaller is '$($signed.Status)'" }
    if ($signed.SignerCertificate.GetNameInfo('SimpleName', $false) -cne 'Microsoft Corporation') {
        return 'its uninstaller is signed by somebody else'
    }
}

function Get-FirstSnapshot {
    # -> file and folders of the oldest snapshot without a .done file, or nothing
    $names = @(Get-ChildItem -LiteralPath (Get-SnapshotFolder) -Force | ForEach-Object { $_.Name })
    $name = $names | Where-Object { $_ -like 'onedrive-*.json' -and $names -notcontains "$_.done" } |
        Sort-Object | Select-Object -First 1
    if (-not $name) { return }
    $file = Join-Path (Get-SnapshotFolder) $name
    $good = $false
    try {
        $data = ConvertFrom-Json ([IO.File]::ReadAllText($file))
        $counts = @($data.folders | Where-Object { $_ })
        $wrong = @($counts | Where-Object { $_.path -isnot [string] -or -not $_.path -or $_.entries -isnot [int] })
        $good = $data.format -eq 1 -and $null -ne $data.folders -and -not $wrong.Count
    } catch { $good = $false }
    if (-not $good) { throw "the first snapshot cannot be used ($name): do not delete or change it, tell the owner" }
    return @{ file = $file; folders = $counts }
}

function Get-FolderProblem($First, [int]$Limit) {
    # -> nothing when every folder has the same number of entries as in the first snapshot, in this and every earlier run
    $mark = $First.file + '.changed'
    if ($null -eq (Get-PathAttributes $mark)) {
        $different = $false
        foreach ($one in $First.folders) {
            if ((Get-EntryCount $one.path $Limit) -ne $one.entries) { $different = $true }
        }
        if (-not $different) { return }
        Save-ProtectedFile $mark ([Text.Encoding]::ASCII.GetBytes('changed')) $false
        [void]$made.Remove($mark)  # it stays when this run is refused
    }
    return 'its folders are not as in the first snapshot: ask the owner'
}

function Invoke-Uninstaller([string]$File) {
    # Nobody can change the locked file until it has started. Then it is let go: the uninstaller removes it.
    try {
        $process = Start-Process -FilePath $File -ArgumentList '/uninstall' -PassThru
        $null = $process.Handle  # without it, the exit code can be lost
    } finally { $lock.Dispose() }
    if (-not $process.WaitForExit([int][math]::Max(0, ($latestEnd - (Get-Age)) * 1000))) {
        throw 'its uninstaller is still running: wait until it ends, then run this again'
    }
    $script:exitCode = 'unknown'
    if ($null -ne $process.ExitCode) { $script:exitCode = $process.ExitCode }
    # A part of it can still run for a short time
    for ($i = 0; $i -lt 15 -and (Get-Age) -lt $latestEnd -and @(Get-OneDriveLeft).Count; $i++) { Start-Sleep 2 }
}

if ($ShopMode -cne 'onedrive') { Exit-Unchanged 'choice' 'it must be onedrive' }
if ($ShopText) { Exit-Unchanged 'text' 'onedrive takes none' }

# --- 1. The checks and the snapshot: all of it, or nothing is changed ---
try {
    foreach ($key in 'HKLM:\SOFTWARE\', 'HKLM:\SOFTWARE\WOW6432Node\') {
        if (Test-Path -LiteralPath ($key + $uninstallPath)) { throw 'it is installed for all users: that is never removed' }
    }
    $first = Get-FirstSnapshot
    $left = @(Get-OneDriveLeft)
    if ($left -contains 'OneDriveSetup.exe') { throw 'OneDriveSetup.exe is running: wait until it ends, then run this again' }
    if ($left.Count) {
        $roots = @(Get-OneDriveFolders)
        foreach ($name in 'DesktopDirectory', 'MyDocuments', 'MyPictures') {
            $path = (Get-RealPath (Get-UserFolder $name)) + '\'
            if ($path -match '\\OneDrive( - [^\\]+)?\\' -or
                @($roots | Where-Object { $path.StartsWith($_ + '\', 'OrdinalIgnoreCase') }).Count) {
                throw 'Desktop, Documents or Pictures are inside OneDrive'
            }
        }
        if ($first) {
            $problem = Get-FolderProblem $first $latestStart
            if ($problem) { throw $problem }
        } else { $counts = @(foreach ($path in $roots) { @{ path = $path; entries = Get-EntryCount $path $latestStart } }) }
        $setup = Get-OneDriveSetup
        $lock = [IO.File]::Open($setup, 'Open', 'Read', 'Read')  # only this file, not others in its folder
        $problem = Get-SignatureProblem $setup
        if ($problem) { throw $problem }
        foreach ($key in @(Get-AccountKeys)) {
            if ($key.GetValueNames() | Where-Object { 'UserEmail', 'UserCID', 'cid' -contains $_ }) {
                throw 'an account is or may be signed in'
            }
        }
        if (-not $first) {
            $file = Save-Snapshot 'onedrive' ([ordered]@{
                format = 1
                left = $left
                folders = $counts
                entry = Get-RegValue $entryKey 'UninstallString'
                autostart = Get-RegValue $runKey 'OneDrive'
            })
            $first = @{ file = $file; folders = $counts }
        }
        if ((Get-Age) -gt $latestStart) { throw $late }
    }
} catch {
    # Only our own texts: another error's message can hold a path
    $type = $_.Exception.GetType().Name
    if ($type -cne 'RuntimeException') { Exit-Unchanged 'OneDrive' "a check failed ($type)" }
    Exit-Unchanged 'OneDrive' $_
}
if ($first) { "snapshot: $($first.file)" }

# --- 2. Apply ---
if ($left.Count) { Invoke-Apply 'OneDrive' { Invoke-Uninstaller $setup } }

# --- 3. Read back, then print ---
# The exit code alone decides nothing: in the field it was not 0 after an uninstall that had worked
if ($null -ne $exitCode) { "info: the OneDrive uninstaller ended with exit code $exitCode (what is left decides)" }
$good = 'ok OneDrive: it was not installed'
if ($first) { $good = 'removed OneDrive' }
Write-Result 'OneDrive' {
    $now = @(Get-OneDriveLeft)
    if ($now.Count) { "still there: $($now -join ', ')" }
    elseif ($applyErrors.ContainsKey('OneDrive')) { 'it is gone' }
} $good
if ($first) {
    Write-Result 'OneDrive folders' { Get-FolderProblem $first $latestCount }
    if (-not $failed.Count) {
        $done = $first.file + '.done'
        Invoke-Apply 'end mark' { Save-ProtectedFile $done ([Text.Encoding]::ASCII.GetBytes('done')) $false }
        Write-Result 'end mark' { if ($null -eq (Get-PathAttributes $done)) { 'it was not saved: run this again' } }
    }
}
Exit-WithResult
