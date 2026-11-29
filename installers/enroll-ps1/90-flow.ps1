
# The flow, last: a truncated download defines functions but runs nothing.
$enrollRef = $env:REMOTEOS_MCP_REF
if (-not $enrollRef) { $enrollRef = 'main' }
$enrollRing = $env:REMOTEOS_MCP_RING
# Set by the elevated relaunch; out of the environment, so a later run in this console is not taken for one
$enrollRelaunched = [bool]$env:REMOTEOS_MCP_RELAUNCHED
Remove-Item Env:REMOTEOS_MCP_RELAUNCHED -ErrorAction SilentlyContinue
# An explicit key leaves the environment before the first child (#12): only the installer gets it back
$enrollKey = $env:REMOTEOS_MCP_AUTH_KEY
Remove-Item Env:REMOTEOS_MCP_AUTH_KEY -ErrorAction SilentlyContinue
$enrollExit = Invoke-RemoteOSEnroll -Ref $enrollRef -Ring $enrollRing -AuthKey $enrollKey -Relaunched $enrollRelaunched
$enrollKey = $null
# irm | iex: `exit` would close the person's console before they read it, so only a file run exits
if ($PSCommandPath) { exit $enrollExit }
$global:LASTEXITCODE = $enrollExit
