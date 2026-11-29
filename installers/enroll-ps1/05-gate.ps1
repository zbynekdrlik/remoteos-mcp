
# --- install.ps1's own checks (#141): this script relaunches before install.ps1 can check anything. ---
# Exact copies, because only one file is downloaded; tests/test_enroll_wrappers.py compares them.

function Get-RemoteOSElevationAction([Parameter(Mandatory)][bool]$IsAdmin, [Parameter(Mandatory)][bool]$Interactive,
                                     [Parameter(Mandatory)][bool]$ExplicitKey, [Parameter(Mandatory)][bool]$Relaunched) {
    # Mandatory inputs: a dropped argument is never read as $false. -> 'proceed' | 'relaunch' | 'fail' (pure).
    # A relaunch that is still not elevated (UAC off, a standard user) fails, so relaunches never chain.
    if ($IsAdmin) { return 'proceed' }
    if ($Interactive -and -not $ExplicitKey -and -not $Relaunched) { return 'relaunch' }
    return 'fail'
}

function Test-RemoteOSInteractiveSession([string]$SshConnection, [string]$SshClient, [Parameter(Mandatory)][int]$SessionId,
                                         [Parameter(Mandatory)][bool]$InputRedirected) {
    # A person at the desktop: not SSH, not session 0, stdin the console (else nobody answers UAC)
    return [bool]((-not $SshConnection) -and (-not $SshClient) -and $SessionId -ne 0 -and -not $InputRedirected)
}

function Test-RemoteOSRing([string]$Ring) {
    # Empty = keep what the box has
    return [bool](-not $Ring -or $Ring -ceq 'stable' -or $Ring -ceq 'canary')
}

function Test-RemoteOSEnrollAdmin {
    return ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}
