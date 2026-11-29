# The contract of the shop PC settings scripts: run-settings.sh sends this file, then one of them.
# 1. The script saves the old values (and which ones were absent) to a new file in
#    %ProgramData%\remoteos-shop-pc. If that fails, nothing is changed.
# 2. It applies every setting. One that fails does not stop the others.
# 3. It reads every setting back, and only then prints its line. Any problem = a FAILED line and exit 1.
# ASCII only (Windows PowerShell 5.1).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$failed = New-Object System.Collections.ArrayList
$applyErrors = @{}
$seen = 0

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

function Save-Snapshot([string]$Prefix, $Data) {
    # -> the new file's path. Never over an older snapshot, and only when it reads back the same
    $folder = Join-Path $env:ProgramData 'remoteos-shop-pc'
    [void][IO.Directory]::CreateDirectory($folder)
    $file = Join-Path $folder ("$Prefix-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 6) + '.json')
    $json = ConvertTo-Json -InputObject $Data -Depth 6
    $stream = New-Object IO.FileStream($file, [IO.FileMode]::CreateNew)  # never over an older snapshot
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    if ([IO.File]::ReadAllText($file) -cne $json) { throw 'the saved snapshot reads back differently' }
    return $file
}

function Exit-Unchanged([string]$Stage, $Reason) {
    # Only before the first change
    $text = "$Reason"
    if ($Reason -is [System.Management.Automation.ErrorRecord]) { $text = "$($Reason.Exception.Message)" }
    "FAILED ${Stage}: $(($text -replace '\s+', ' ').Trim()); nothing was changed"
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

