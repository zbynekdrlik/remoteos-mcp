# Shop PC: performance settings, no idle sleep or hibernation, a clean taskbar. Deletes no files and no programs.
# 1. Saves the old values (and which ones were absent) to a new file in %ProgramData%\remoteos-shop-pc.
#    If that fails, nothing is changed.
# 2. Applies every setting and restarts explorer (it can write its own values as it closes).
# 3. Reads every setting back and only then prints its line. Any problem = a FAILED line and exit 1.
# Run it through the MCP Shell as the desktop user. Before that, check that OneDrive is not signed in.
# ASCII only (Windows PowerShell 5.1).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$high = '8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c'
$subSleep = '238c9fa8-0aad-41ed-83f4-97be242c8f20'
$idle = @{ standby = '29f6c1db-86da-48c5-9fdb-f2b67b1f44da'; hibernate = '9d7815a6-7ee4-497e-8888-515a05a02364' }
$serviceNames = 'WSearch', 'SysMain', 'DiagTrack'
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$powerKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Power'
$hiberfil = 'C:\hiberfil.sys'
$v = 'HKCU:\Software\Microsoft\Windows\CurrentVersion'
$values = @(
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'StartupBoostEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'BackgroundModeEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Windows\CloudContent', 'DisableWindowsConsumerFeatures', 1),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Windows\DataCollection', 'AllowTelemetry', 1),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Windows\Windows Feeds', 'EnableFeeds', 0),
    @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer', 'HideSCAMeetNow', 1),
    @("$v\Explorer\VisualEffects", 'VisualFXSetting', 2),
    @("$v\Explorer\Advanced", 'TaskbarAnimations', 0),
    @("$v\Themes\Personalize", 'EnableTransparency', 0),
    @("$v\Search", 'SearchboxTaskbarMode', 0),
    @("$v\Explorer\Advanced", 'ShowTaskViewButton', 0),
    @("$v\Explorer\Advanced", 'ShowCortanaButton', 0),
    @("$v\Explorer\Advanced\People", 'PeopleBand', 0)
)
# VisualFXSetting is only the choice shown in the Performance dialog: the effects themselves are set through
# SystemParametersInfo (its "get" action; "set" is the next number)
$animations = @(
    @(0x0048, 'window minimize/maximize'), @(0x1042, 'controls and windows'), @(0x1002, 'menus'),
    @(0x1004, 'combo boxes'), @(0x1006, 'list scrolling'), @(0x1014, 'selection fade'), @(0x1016, 'tooltips')
)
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

function Get-AutostartNames {
    if (-not (Test-Path -LiteralPath $run)) { return }
    (Get-Item -LiteralPath $run).GetValueNames() | Where-Object { $_ -eq 'OneDrive' -or $_ -like 'MicrosoftEdgeAutoLaunch*' }
}

function Get-OneDriveTasks { Get-ScheduledTask | Where-Object { $_.TaskName -like 'OneDrive*' } }

function Invoke-Powercfg {
    powercfg @args | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "powercfg $($args -join ' ') ended with exit code $LASTEXITCODE" }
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

# --- 1. The snapshot: all of it, or nothing is changed ---
try {
    if (-not ('ShopPcSystem' -as [type])) {
        Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.Runtime.InteropServices;
public static class ShopPcSystem {
  [StructLayout(LayoutKind.Sequential)] struct AnimationInfo { public int Size; public int MinAnimate; }
  [DllImport("powrprof.dll")] static extern uint PowerGetActiveScheme(IntPtr root, out IntPtr scheme);
  [DllImport("powrprof.dll")] static extern uint PowerReadACValueIndex(IntPtr root, ref Guid scheme, ref Guid sub, ref Guid setting, out uint value);
  [DllImport("powrprof.dll")] static extern uint PowerReadDCValueIndex(IntPtr root, ref Guid scheme, ref Guid sub, ref Guid setting, out uint value);
  [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr p);
  [DllImport("user32.dll", SetLastError=true)] static extern bool SystemParametersInfoW(uint action, uint param, IntPtr pv, uint flags);
  [DllImport("user32.dll", SetLastError=true)] static extern bool SystemParametersInfoW(uint action, uint param, ref int value, uint flags);
  [DllImport("user32.dll", SetLastError=true)] static extern bool SystemParametersInfoW(uint action, uint param, ref AnimationInfo info, uint flags);
  static void Need(bool ok) { if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }
  public static string ActiveScheme() {
    IntPtr p; uint r = PowerGetActiveScheme(IntPtr.Zero, out p); if (r != 0) throw new Win32Exception((int)r);
    Guid g = (Guid)Marshal.PtrToStructure(p, typeof(Guid)); LocalFree(p); return g.ToString(); }
  // Seconds (0 = never), -1 = the plan has no such value
  public static long PowerValue(string scheme, string sub, string setting, bool ac) {
    Guid a = new Guid(scheme), b = new Guid(sub), c = new Guid(setting); uint v;
    uint r = ac ? PowerReadACValueIndex(IntPtr.Zero, ref a, ref b, ref c, out v) : PowerReadDCValueIndex(IntPtr.Zero, ref a, ref b, ref c, out v);
    if (r == 2) return -1;
    if (r != 0) throw new Win32Exception((int)r);
    return v; }
  public static bool Animation(int get) {
    if (get == 0x48) { AnimationInfo i = new AnimationInfo(); i.Size = Marshal.SizeOf(i);
      Need(SystemParametersInfoW(0x48, (uint)i.Size, ref i, 0)); return i.MinAnimate != 0; }
    int on = 0; Need(SystemParametersInfoW((uint)get, 0, ref on, 0)); return on != 0; }
  public static void AnimationOff(int get) {
    if (get == 0x48) { AnimationInfo i = new AnimationInfo(); i.Size = Marshal.SizeOf(i);
      Need(SystemParametersInfoW(0x49, (uint)i.Size, ref i, 1)); return; }
    Need(SystemParametersInfoW((uint)get + 1, 0, IntPtr.Zero, 1)); }
}
'@
    }
    $active = [ShopPcSystem]::ActiveScheme()
    $snapshot = [ordered]@{
        format = 1
        taken = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz', [Globalization.CultureInfo]::InvariantCulture)
        registry = @(
            foreach ($item in $values) { Get-RegValue $item[0] $item[1] }
            Get-RegValue $powerKey 'HibernateEnabled'
            foreach ($name in $serviceNames) { Get-RegValue "HKLM:\SYSTEM\CurrentControlSet\Services\$name" 'DelayedAutostart' }
        )
        autostart = @(foreach ($name in @(Get-AutostartNames)) { Get-RegValue $run $name })
        services = @(foreach ($name in $serviceNames) {
            # A wildcard with no match is no error, so any error here is a real one
            $service = Get-Service -Name "$name*" | Where-Object { $_.Name -eq $name }
            # Stop-Service -Force also stops the services that depend on it
            $dependents = @(foreach ($one in $service.DependentServices) {
                @{ name = $one.Name; status = "$($one.Status)"; startType = "$($one.StartType)" }
            })
            @{ name = $name; exists = [bool]$service; startType = "$($service.StartType)"; status = "$($service.Status)"
               dependents = $dependents }
        })
        tasks = @(foreach ($task in @(Get-OneDriveTasks)) {
            @{ name = $task.TaskName; path = $task.TaskPath; state = "$($task.State)" }
        })
        activeScheme = $active
        power = @(foreach ($scheme in $active, $high) { foreach ($which in 'standby', 'hibernate') { foreach ($ac in $true, $false) {
            @{ scheme = $scheme; setting = $which; ac = $ac
               seconds = [ShopPcSystem]::PowerValue($scheme, $subSleep, $idle[$which], $ac) }
        } } })
        hiberfil = (Test-Path -LiteralPath $hiberfil)
        animations = @(foreach ($item in $animations) {
            @{ action = $item[0]; name = $item[1]; on = [ShopPcSystem]::Animation($item[0]) }
        })
    }
    $folder = Join-Path $env:ProgramData 'remoteos-shop-pc'
    [void][IO.Directory]::CreateDirectory($folder)
    $file = Join-Path $folder ("optimize-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 6) + '.json')
    $json = ConvertTo-Json -InputObject $snapshot -Depth 6
    $stream = New-Object IO.FileStream($file, [IO.FileMode]::CreateNew)  # never over an older snapshot
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    if ([IO.File]::ReadAllText($file) -cne $json) { throw 'the saved snapshot reads back differently' }
} catch {
    "FAILED snapshot: $(("$($_.Exception.Message)" -replace '\s+', ' ').Trim()); nothing was changed"
    'RESULT: FAILED (1): snapshot'
    exit 1
}
"snapshot: $file"

# --- 2. Apply ---
Invoke-Apply 'power plan: High performance' { Invoke-Powercfg /setactive $high }
foreach ($which in 'standby', 'hibernate') {
    foreach ($source in 'ac', 'dc') {
        Invoke-Apply "$which-timeout-$source" { Invoke-Powercfg /change "$which-timeout-$source" 0 }
    }
}
Invoke-Apply 'hibernation off' { Invoke-Powercfg /hibernate off }  # after its timeouts
$present = @($snapshot.services | Where-Object { $_.exists } | ForEach-Object { $_.name })
foreach ($name in $present) {
    Invoke-Apply "service $name" {
        Set-Service -Name $name -StartupType Disabled
        Stop-Service -Name $name -Force
    }
}
$autostart = @($snapshot.autostart | ForEach-Object { $_.name })
foreach ($name in $autostart) { Invoke-Apply "autostart $name" { Remove-ItemProperty -LiteralPath $run -Name $name } }
foreach ($task in $snapshot.tasks) {
    Invoke-Apply "task $($task.name)" { Disable-ScheduledTask -TaskName $task.name -TaskPath $task.path }
}
foreach ($item in $values) {
    Invoke-Apply "$($item[0]) $($item[1])" {
        if (-not (Test-Path -LiteralPath $item[0])) { New-Item -Path $item[0] -Force }
        New-ItemProperty -LiteralPath $item[0] -Name $item[1] -Value $item[2] -PropertyType DWord -Force
    }
}
foreach ($item in $animations) { Invoke-Apply "animation: $($item[1])" { [ShopPcSystem]::AnimationOff($item[0]) } }
Invoke-Apply 'explorer' {
    if (Get-Process -Name explorer -ErrorAction SilentlyContinue) { Stop-Process -Name explorer -Force }
    Start-Sleep 6
    if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue)) { Start-Process explorer }
    Start-Sleep 10
}

# --- 3. Read back, then print ---
Write-Result 'power plan: High performance' {
    $now = [ShopPcSystem]::ActiveScheme()
    if ($now -ne $high) { "the active plan is $now" }
}
foreach ($which in 'standby', 'hibernate') {
    foreach ($source in 'ac', 'dc') {
        Write-Result "$which-timeout-$source" {
            $now = [ShopPcSystem]::PowerValue([ShopPcSystem]::ActiveScheme(), $subSleep, $idle[$which], ($source -eq 'ac'))
            if ($now -ne 0) { "the value is $now" }
        }
    }
}
Write-Result 'hibernation off' {
    $now = Get-RegValue $powerKey 'HibernateEnabled'
    if (-not $now.exists -or $now.value -ne 0) { "HibernateEnabled is '$($now.value)'" }
    if (Test-Path -LiteralPath $hiberfil) { 'hiberfil.sys is still there' }
}
foreach ($name in $serviceNames) {
    if ($present -notcontains $name) { "ok service ${name}: not installed"; continue }
    Write-Result "service $name" {
        $service = Get-Service -Name $name
        if ("$($service.StartType)" -ne 'Disabled' -or "$($service.Status)" -ne 'Stopped') {
            "it is $($service.StartType), $($service.Status)"
        }
    }
}
foreach ($name in $autostart) {
    Write-Result "autostart $name" { if (@(Get-AutostartNames) -contains $name) { 'it is still there' } } "removed autostart $name"
}
foreach ($task in $snapshot.tasks) {
    Write-Result "task $($task.name)" {
        $now = @(Get-OneDriveTasks | Where-Object { $_.TaskName -eq $task.name -and $_.TaskPath -eq $task.path })
        foreach ($one in $now) { if ("$($one.State)" -ne 'Disabled') { "it is $($one.State)" } }
    }
}
foreach ($item in $values) {
    Write-Result "$($item[0]) $($item[1])" {
        $now = Get-RegValue $item[0] $item[1]
        if (-not $now.exists) { 'it is absent' }
        elseif ($now.kind -ne 'DWord' -or $now.value -ne $item[2]) { "it is $($now.value) ($($now.kind))" }
    }
}
foreach ($item in $animations) {
    Write-Result "animation: $($item[1])" { if ([ShopPcSystem]::Animation($item[0])) { 'it is still on' } }
}
Write-Result 'explorer' { if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue)) { 'it is not running' } }

# Information only: not a setting, so it cannot fail the run, but it says when it could not be read
try {
    $cpu = (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average
    $free = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1KB)
    "info: cpu $cpu %, free RAM $free MB"
} catch { "info: cpu and RAM could not be read: $($_.Exception.Message)" }

if ($failed.Count) { "RESULT: FAILED ($($failed.Count)): $($failed -join ', ')"; exit 1 }
"RESULT: OK, $seen settings read back"
exit 0
