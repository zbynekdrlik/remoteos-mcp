# Shared by the scripts that set-autologon.sh sends over SSH (autologon.ps1, rustdesk.ps1): it goes in front
# of the script as one text. The script sets $S (Stage, Mutex, Kind, Cur, New, Compare) and $LockName before it
# calls any of these. ASCII only (Windows PowerShell 5.1).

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
        Say "NOTE: an earlier run ended without releasing the lock. What it did is not known: $($S.Compare) The state is read again now."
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

function Format-Time($Time) {
    if ($null -eq $Time) { return 'never' }
    return $Time.ToString('yyyy-MM-dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)
}
