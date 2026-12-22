# --- Shared with uninstall.ps1 (#167): scripts/build_installers.py puts this part into both ---------

function Get-RemoteOSDesktopUser([string[]]$Sessions) {
    # The account signed in at the console, from the lines of `query user`; none = $null
    foreach ($line in $Sessions) {
        # The name comes first and may hold spaces; `>` marks the session of this run
        if ($line -match '^[\s>]*(\S.*?)\s+console\s+\d+\s+Active\b') { return $Matches[1] }
    }
    return $null
}

function Get-RemoteOSAccount([string]$User) {
    # The account as a SID. The computer name comes first: where computer and user share a name,
    # the bare name does not translate. A domain user only resolves bare.
    foreach ($name in @("$env:COMPUTERNAME\$User", $User)) {
        try {
            return (New-Object System.Security.Principal.NTAccount($name)).Translate([System.Security.Principal.SecurityIdentifier])
        } catch { continue }
    }
    throw "the account $User does not exist on this box"
}

function Get-RemoteOSProfilePath([string]$User,
        [string]$ProfileListRoot = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList') {
    # The account's profile folder from its SID (#167), never C:\Users\<name>: a folder may be named
    # otherwise (a renamed account, a .DOMAIN or .000 suffix). No account, no entry or no folder = $null,
    # never another account's profile. The registry provider expands a REG_EXPAND_SZ on read; a REG_SZ
    # holding %VAR% is expanded here.
    try { $sid = (Get-RemoteOSAccount $User).Value } catch { return $null }
    $entry = Get-ItemProperty -LiteralPath (Join-Path $ProfileListRoot $sid) -Name ProfileImagePath -ErrorAction SilentlyContinue
    if (-not $entry -or -not $entry.ProfileImagePath) { return $null }
    $path = [Environment]::ExpandEnvironmentVariables([string]$entry.ProfileImagePath)
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { return $null }
    return $path
}

function Test-RemoteOSLink([string]$Path) {
    # Fail closed: a path that exists but cannot be read counts as a link
    try { $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop }
    catch [System.Management.Automation.ItemNotFoundException] { return $false }
    catch { return $true }
    return [bool]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

function Remove-RemoteOSTree([string]$Path) {
    # Never through a planted link (5.1's Remove-Item -Recurse enters a junction): a link goes alone, a
    # directory entry by entry (.NET Framework's recursive Delete throws on a junction inside)
    if (Test-RemoteOSLink $Path) { [System.IO.Directory]::Delete($Path); return }
    if (-not (Test-Path -LiteralPath $Path)) { return }
    foreach ($entry in ([System.IO.DirectoryInfo]$Path).GetFileSystemInfos()) {
        if ($entry -is [System.IO.DirectoryInfo]) { Remove-RemoteOSTree $entry.FullName }
        else { $entry.Attributes = 'Normal'; $entry.Delete() }
    }
    [System.IO.Directory]::Delete($Path)
}

