function Exit-RemoteOSUninstaller {
    # Only before the first change. `exit` in a piped run closes the person's console: Enter first
    if (-not $PSCommandPath -and -not [Console]::IsInputRedirected) { try { Read-Host "  Press Enter to close" | Out-Null } catch {} }
    exit 1
}

Write-Host ""
Write-Host "  RemoteOS MCP Uninstaller" -ForegroundColor Cyan
Write-Host ""

# --- The elevation gate: the tasks, the firewall rule and ProgramData need it, so a run without it changes nothing ---
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "  [X] The RemoteOS MCP uninstaller needs an elevated (Administrator) PowerShell -- nothing was changed on this box" -ForegroundColor Red
    Exit-RemoteOSUninstaller
}

# --- The desktop user's profile (#167), as the installer finds it: never guessed from the name, never the running admin's ---
$desktopUser = Get-RemoteOSDesktopUser @(query user 2>&1 | ForEach-Object { "$_" })
if (-not $desktopUser) {
    # Nobody at the console, or a Windows whose `query user` is missing or not in English: the server's task names its account
    $desktopUser = (Get-ScheduledTask -TaskName "RemoteOSMCP" -TaskPath "\" -ErrorAction SilentlyContinue).Principal.UserId
}
if (-not $desktopUser) {
    Write-Host "  [X] Nobody is signed in at the console and no RemoteOSMCP task names an account, so the desktop user is unknown" -ForegroundColor Red
    Write-Host "      -- nothing was changed on this box" -ForegroundColor Red
    Write-Host "      Sign in at the PC as the user the server ran for, and run the uninstaller there." -ForegroundColor Yellow
    Write-Host "      Already signed in there: delete .remoteos-mcp in that user's profile and $env:ProgramData\remoteos-mcp by hand." -ForegroundColor Yellow
    Exit-RemoteOSUninstaller
}
if ($env:USERNAME -ieq $desktopUser) {
    $desktopProfile = $env:USERPROFILE
} else {
    $desktopProfile = Get-RemoteOSProfilePath $desktopUser
}
if (-not $desktopProfile) {
    Write-Host "  [X] No profile folder found for the desktop user ${desktopUser}: the account does not resolve to a SID" -ForegroundColor Red
    Write-Host "      on this box, or ProfileList has no existing folder for its SID -- nothing was changed on this box" -ForegroundColor Red
    Write-Host "      Run the uninstaller as $desktopUser with administrator rights." -ForegroundColor Yellow
    Exit-RemoteOSUninstaller
}
$ConfigDir = "$desktopProfile\.remoteos-mcp"
$DataDir = Join-Path $env:ProgramData 'remoteos-mcp'
Write-Host "  Target user: $desktopUser ($desktopProfile)" -ForegroundColor Gray

# Stop running server: its restart loop, the launcher and python (Win32_Process: 5.1's Get-Process has no CommandLine)
Write-Host "  [1/4] Stopping server..." -ForegroundColor White
schtasks /End /TN "RemoteOSMCP" 2>&1 | Out-Null
Get-CimInstance Win32_Process | Where-Object {
    $_.ProcessId -ne $PID -and ($_.CommandLine -match "-m remoteos" -or $_.CommandLine -match "start-remoteos")
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host "        Done" -ForegroundColor Green

# Remove scheduled tasks
Write-Host "  [2/4] Removing scheduled tasks..." -ForegroundColor White
foreach ($task in @("RemoteOSMCP", "RemoteOSMCP-Upgrade", "RemoteOSMCP-Updater", "RemoteOSMCP-Rollback")) {
    Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
}
Write-Host "        Done" -ForegroundColor Green

# Remove firewall rule
Write-Host "  [3/4] Removing firewall rule..." -ForegroundColor White
Remove-NetFirewallRule -DisplayName "RemoteOS MCP" -ErrorAction SilentlyContinue
Write-Host "        Done" -ForegroundColor Green

# Remove config and the wheelhouses
Write-Host "  [4/4] Removing config..." -ForegroundColor White
foreach ($folder in @($ConfigDir, $DataDir)) {
    try { Remove-RemoteOSTree $folder } catch { Write-Host "        [!] Could not remove ${folder}: $_" -ForegroundColor Yellow }
}
Write-Host "        Done" -ForegroundColor Green

# Also clean up legacy winremote-mcp if present
Unregister-ScheduledTask -TaskName "WinRemoteMCP", "WinRemote MCP Server" -Confirm:$false -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName "WinRemote MCP" -ErrorAction SilentlyContinue
try { Remove-RemoteOSTree "$desktopProfile\.winremote-mcp" } catch {}

# Uninstall pip package
Write-Host ""
$uninstallPip = Read-Host "  Also uninstall remoteos-mcp pip package? (y/N)"
if ($uninstallPip -eq "y") {
    python -m pip uninstall remoteos-mcp -y 2>&1 | Out-Null
    python -m pip uninstall winremote-mcp -y 2>&1 | Out-Null
    Write-Host "  Package removed" -ForegroundColor Green
}

Write-Host ""
Write-Host "  Uninstall complete." -ForegroundColor Cyan
Write-Host "  Don't forget to remove the MCP connection from Claude Code:" -ForegroundColor Gray
Write-Host "  claude mcp remove win-$($env:COMPUTERNAME.ToLower())" -ForegroundColor Gray
Write-Host ""
