
function Test-RemoteOSEnrollRef([string]$Ref) {
    # A plain git ref name: it goes into a URL and into the elevated relaunch's command
    return [bool]($Ref -and $Ref.Length -le 100 -and $Ref -cmatch '^[A-Za-z0-9][A-Za-z0-9._/-]*\z' -and
        $Ref -notmatch '\.\.')
}

function Get-RemoteOSEnrollHostName([string]$Name) {
    # The log header's hostname: letters, digits and . _ - only, else 'unknown'
    if ($Name -and $Name.Length -le 64 -and $Name -cmatch '^[A-Za-z0-9._-]+\z') { return $Name }
    return 'unknown'
}

function Get-RemoteOSEnrollRelaunchCommand([string]$Raw, [string]$Ref, [string]$Ring) {
    # What the elevated window runs: this script again at the same ref, then it waits for Enter so the
    # person reads the result, and exits with the run's code (the piped run leaves it in $LASTEXITCODE).
    # $Ref passed Test-RemoteOSEnrollRef and $Ring Test-RemoteOSRing: no quote can be in them. An empty ring
    # keeps the box's. The RELAUNCHED mark makes a window that is still not elevated stop, not relaunch again.
    # A failed download leaves no code: 1, never a silent 0.
    return "`$env:REMOTEOS_MCP_REF = '$Ref'; `$env:REMOTEOS_MCP_RING = '$Ring'; " +
        "`$env:REMOTEOS_MCP_RELAUNCHED = '1'; `$enrollCode = 1; " +
        "try { irm '$Raw/$Ref/enroll.ps1' | iex; if (`$null -ne `$LASTEXITCODE) { `$enrollCode = `$LASTEXITCODE } } " +
        "catch { Write-Host `"  [X] `$_`" -ForegroundColor Red }; " +
        "try { Read-Host '  Press Enter to close' | Out-Null } catch {}; exit `$enrollCode"
}

function Get-RemoteOSLogTail([string]$Text, [int]$Chars) {
    if ($Text.Length -le $Chars) { return $Text }
    return $Text.Substring($Text.Length - $Chars)
}

function Send-RemoteOSInstallLog([string]$Url, [string]$Text, [string]$HostName, [int]$ExitCode) {
    # The tail of the install log to dev1 (POST <endpoint>log), so a failure is readable there with no one
    # typing anything here. -> $true when dev1 answered ok. Best effort: never throws.
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes((Get-RemoteOSLogTail -Text $Text -Chars $EnrollLogTailChars))
        $headers = @{ 'X-Remoteos-Host' = (Get-RemoteOSEnrollHostName $HostName); 'X-Remoteos-Os' = 'windows';
                      'X-Remoteos-Exit' = "$ExitCode" }
        $reply = Invoke-WebRequest -Method Post -Uri ($Url + 'log') -Body $bytes -Headers $headers -UseBasicParsing `
            -ContentType 'text/plain; charset=utf-8' -UserAgent 'remoteos-enroll' -TimeoutSec 30 -MaximumRedirection 0
        $content = $reply.Content
        # A reply with no text content type comes back as bytes
        if ($content -is [byte[]]) { $content = [System.Text.Encoding]::UTF8.GetString($content) }
        return ("$content".Trim() -ceq 'ok')
    } catch {
        return $false
    }
}

function Invoke-RemoteOSEnrolledInstall([string]$InstallerPath, [string]$LogPath, [string]$Ref, [string]$Ring,
                                        [string]$AuthKey) {
    # The installer as a CHILD powershell (an `exit` in it must not end this script), with the enrollment
    # values (and an explicit key: never an argument) in its environment only while it runs. Its output is shown and kept in $LogPath. -> its exit code.
    # A retry in the same console must find the caller's ref and ring again (#141)
    $callerRef = $env:REMOTEOS_MCP_REF
    $callerRing = $env:REMOTEOS_MCP_RING
    $env:REMOTEOS_ENROLL = $EnrollUrl
    $env:REMOTEOS_ENROLL_SSH_KEY = $EnrollSshKey
    $env:REMOTEOS_MCP_REF = $Ref
    $env:REMOTEOS_MCP_RING = $Ring
    $env:REMOTEOS_MCP_AUTH_KEY = $AuthKey
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'  # 5.1 turns a native stderr line under 2>&1 into an error with Stop
    try {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $InstallerPath 2>&1 |
            ForEach-Object { "$_" } | Tee-Object -FilePath $LogPath | Out-Host
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
        Remove-Item Env:REMOTEOS_ENROLL -ErrorAction SilentlyContinue
        Remove-Item Env:REMOTEOS_ENROLL_SSH_KEY -ErrorAction SilentlyContinue
        $env:REMOTEOS_MCP_REF = $callerRef  # $null removes it
        $env:REMOTEOS_MCP_RING = $callerRing
        Remove-Item Env:REMOTEOS_MCP_AUTH_KEY -ErrorAction SilentlyContinue
    }
}

function Invoke-RemoteOSEnroll([string]$Ref, [string]$Ring, [string]$AuthKey, [bool]$Relaunched) {
    # The whole run. -> the exit code; the caller decides whether to exit (an irm | iex console stays open).
    Write-Host ""
    Write-Host "  RemoteOS MCP - enrolling this box with dev1" -ForegroundColor Cyan
    Write-Host ""
    if (-not (Test-RemoteOSEnrollRef $Ref)) {
        Write-Host "  [X] REMOTEOS_MCP_REF is not a plain branch, tag or commit name -- nothing was changed on this box" -ForegroundColor Red
        return 1
    }
    if (-not (Test-RemoteOSRing $Ring)) {
        Write-Host "  [X] REMOTEOS_MCP_RING must be stable or canary -- nothing was changed on this box" -ForegroundColor Red
        return 1
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $interactive = Test-RemoteOSInteractiveSession -SshConnection $env:SSH_CONNECTION -SshClient $env:SSH_CLIENT `
        -SessionId (Get-Process -Id $PID).SessionId -InputRedirected ([Console]::IsInputRedirected)
    $elevation = Get-RemoteOSElevationAction -IsAdmin (Test-RemoteOSEnrollAdmin) -Interactive $interactive `
        -ExplicitKey ([bool]$AuthKey) -Relaunched $Relaunched
    if ($elevation -eq 'fail') {
        Write-Host "  [X] The enrollment needs an elevated (Administrator) PowerShell -- nothing was changed on this box" -ForegroundColor Red
        if ($Relaunched) {
            Write-Host "      The elevated relaunch is still not elevated (is UAC turned off for a standard user?):" -ForegroundColor Yellow
            Write-Host "      run the line from an administrator account." -ForegroundColor Yellow
        } elseif ($interactive) {
            Write-Host "      REMOTEOS_MCP_AUTH_KEY cannot cross the UAC elevation: open PowerShell as Administrator," -ForegroundColor Yellow
            Write-Host "      set REMOTEOS_MCP_AUTH_KEY there and run the line again." -ForegroundColor Yellow
        } else {
            Write-Host "      This run is not at a desktop (SSH, session 0, or no console input), so it cannot answer" -ForegroundColor Yellow
            Write-Host "      a UAC prompt: run it as an account with administrator rights." -ForegroundColor Yellow
        }
        return 1
    }
    if ($elevation -eq 'relaunch') {
        # Nothing secret here, so the elevated window simply runs this script again
        Write-Host "  Not elevated: the enrollment continues in an elevated PowerShell window - confirm the UAC prompt." -ForegroundColor Yellow
        $command = Get-RemoteOSEnrollRelaunchCommand -Raw $EnrollRaw -Ref $Ref -Ring $Ring
        $encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($command))
        try {
            $process = Start-Process -FilePath powershell.exe -Verb RunAs -PassThru `
                -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded)
        } catch {
            Write-Host "  [X] The elevation was refused: run PowerShell as Administrator and paste the line again -- nothing was changed on this box" -ForegroundColor Red
            return 1
        }
        $process.WaitForExit()
        Write-Host "  The elevated window finished with exit code $($process.ExitCode)." -ForegroundColor Gray
        return $process.ExitCode
    }
    $work = Join-Path $env:TEMP ("remoteos-enroll-" + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work -Force | Out-Null
    $installer = Join-Path $work 'install.ps1'
    $log = Join-Path $work 'install.log'
    try {
        try {
            Invoke-WebRequest -Uri "$EnrollRaw/$Ref/install.ps1" -OutFile $installer -UseBasicParsing -TimeoutSec 120
        } catch {
            $reason = "Could not download install.ps1 ($Ref): $($_.Exception.Message) -- nothing was changed on this box"
            Write-Host "  [X] $reason" -ForegroundColor Red
            if (Send-RemoteOSInstallLog -Url $EnrollUrl -Text $reason -HostName $env:COMPUTERNAME -ExitCode 1) {
                Write-Host "  The error went to dev1." -ForegroundColor Gray
            }
            return 1
        }
        $code = Invoke-RemoteOSEnrolledInstall -InstallerPath $installer -LogPath $log -Ref $Ref -Ring $Ring -AuthKey $AuthKey
        if ($code -ne 0) {
            Write-Host "  [X] The install failed (exit $code)." -ForegroundColor Red
            $text = ''
            if (Test-Path -LiteralPath $log) { $text = (Get-Content -LiteralPath $log -Raw) }
            if (Send-RemoteOSInstallLog -Url $EnrollUrl -Text "$text" -HostName $env:COMPUTERNAME -ExitCode $code) {
                Write-Host "  The install log went to dev1." -ForegroundColor Gray
            } else {
                Write-Host "  [!] The install log could not be sent to dev1." -ForegroundColor Yellow
            }
            return $code
        }
        Write-Host ""
        Write-Host "  Done: dev1 has this box's registration. It is enrolled once dev1 accepts it." -ForegroundColor Green
        return 0
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
