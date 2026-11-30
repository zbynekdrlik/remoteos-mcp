# Shop PC: performance settings, a screen that stays on, no idle sleep or hibernation, a clean taskbar, no browser
# pop-ups, site notifications or Windows tips. Deletes no files and no programs, and never closes a browser (the
# shop's app runs in one). $ShopText = the sites that may still send notifications (https://host:port, separated by
# spaces). Sent after settings-lib.ps1 (the contract): run-settings.sh <machine> optimize [site...]. Before that,
# check that OneDrive is not signed in, and which sites may send notifications now.
# ASCII only (Windows PowerShell 5.1).
$high = '8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c'
$idle = [ordered]@{  # subgroup, setting
    standby = '238c9fa8-0aad-41ed-83f4-97be242c8f20', '29f6c1db-86da-48c5-9fdb-f2b67b1f44da'
    hibernate = '238c9fa8-0aad-41ed-83f4-97be242c8f20', '9d7815a6-7ee4-497e-8888-515a05a02364'
    monitor = '7516b95f-f776-4464-8c53-06167f40cc99', '3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e'  # the screen
}
$serviceNames = 'WSearch', 'SysMain', 'DiagTrack'
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$powerKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Power'
$hiberfil = 'C:\hiberfil.sys'
$v = 'HKCU:\Software\Microsoft\Windows\CurrentVersion'
$siteRoots = @(foreach ($hive in 'HKLM:\SOFTWARE\Policies', 'HKCU:\SOFTWARE\Policies') { "$hive\Google\Chrome"; "$hive\Microsoft\Edge" })
$allowKeys = @($siteRoots[0..1] | ForEach-Object { "$_\NotificationsAllowedForUrls" })  # only HKLM is ever changed
$sites = @("$ShopText" -split ' ' | Where-Object { $_ } | Select-Object -Unique)
$values = @(
    # The allowed sites are set before the block below
    foreach ($key in $allowKeys) { for ($i = 0; $i -lt $sites.Count; $i++) { , @($key, "$($i + 1)", $sites[$i], 'String') } }
)
$values += @(
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'StartupBoostEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'BackgroundModeEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'TranslateEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'DefaultBrowserSettingEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'HideFirstRunExperience', 1),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'ShowRecommendationsEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'DefaultNotificationsSetting', 2),
    @('HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'PasswordManagerEnabled', 0),  # saved passwords stay
    @('HKLM:\SOFTWARE\Policies\Microsoft\EdgeUpdate', 'CreateDesktopShortcutDefault', 0),  # only for a new install
    # Not here: Chrome's four ad-privacy prompt policies (deprecated in Chromium's definitions)
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'TranslateEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'DefaultBrowserSettingEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'PromotionsEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'FeedbackSurveysEnabled', 0),
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'DefaultNotificationsSetting', 2),
    @('HKLM:\SOFTWARE\Policies\Google\Chrome', 'PasswordManagerEnabled', 0),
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
    @("$v\Explorer\Advanced\People", 'PeopleBand', 0),
    @('HKCU:\Control Panel\Desktop', 'ScreenSaveActive', '0', 'String'),
    # Windows tips and suggestions. Security and print alerts, and notifications in general, are not touched.
    @("$v\UserProfileEngagement", 'ScoobeSystemSettingEnabled', 0)
)
$tips = @('SoftLandingEnabled', 'SystemPaneSuggestionsEnabled', 'SilentInstalledAppsEnabled')
$tips += @(310093, 338388, 338389, 338393, 353694, 353696 | ForEach-Object { "SubscribedContent-${_}Enabled" })
foreach ($name in $tips) { $values += , @("$v\ContentDeliveryManager", $name, 0) }
# VisualFXSetting is only the dialog's choice: SystemParametersInfo sets the effects themselves, and the
# screensaver for the running session (these are its get actions; set is the next number).
$animations = @(
    @(0x0048, 'animation: window minimize/maximize'), @(0x1042, 'animation: controls and windows'),
    @(0x1002, 'animation: menus'), @(0x1004, 'animation: combo boxes'), @(0x1006, 'animation: list scrolling'),
    @(0x1014, 'animation: selection fade'), @(0x1016, 'animation: tooltips'),
    @(0x0010, 'screensaver')
)

function Get-Sites([string]$List) {
    foreach ($root in $siteRoots) {
        $key = "$root\Notifications${List}ForUrls"
        if (Test-Path -LiteralPath $key) {
            foreach ($name in (Get-Item -LiteralPath $key).GetValueNames()) { Get-RegValue $key $name }
        }
    }
}

function Get-SiteConflicts {
    # Exact text only; patterns are not worked out, so with approved sites any blocked entry is a conflict
    foreach ($one in @(Get-Sites 'Allowed')) { if ($sites -cnotcontains $one.value) { $one } }
    if ($sites.Count) { Get-Sites 'Blocked' }
}

function Get-AutostartNames {
    if (-not (Test-Path -LiteralPath $run)) { return }
    (Get-Item -LiteralPath $run).GetValueNames() | Where-Object { $_ -eq 'OneDrive' -or $_ -like 'MicrosoftEdgeAutoLaunch*' }
}

# Tasks only through COM, never the cmdlets (#148). An error in a COM property is only a $null
function Get-TaskValue($From, $Name) {
    $value = $From.$Name
    if ($null -eq $value) { throw "got no $Name" }
    $value
}

function Get-TaskItems($List) {
    $count = Get-TaskValue $List 'Count'
    for ($i = 1; $i -le $count; $i++) {
        $item = $List.Item($i)
        if ($null -eq $item) { throw "got no item $i" }
        $item
    }
}

function Get-TaskRoot {
    $service = New-Object -ComObject Schedule.Service
    [void]$service.Connect()
    $service.GetFolder('\')
}

function Get-FolderTasks($Folder) {
    $script:at = $Folder.Path
    $list = $Folder.GetTasks(1)  # also hidden ones
    foreach ($task in Get-TaskItems $list) {
        $name = Get-TaskValue $task 'Name'
        if ($name -like 'OneDrive*') {
            @{ name = $name; path = Get-TaskValue $task 'Path'
               enabled = Get-TaskValue $task 'Enabled'; state = Get-TaskValue $task 'State' }
        }
    }
    $list = $Folder.GetFolders(0)
    foreach ($one in Get-TaskItems $list) { Get-FolderTasks $one }
}

function Get-OneDriveTasks {
    $script:at = 'connecting'
    try { Get-FolderTasks (Get-TaskRoot) }
    catch { throw "the scheduled tasks could not be read ($at): $($_.Exception.GetType().Name): $($_.Exception.Message)" }
}

function Disable-OneDriveTask($Path) {
    $task = (Get-TaskRoot).GetTask($Path)
    $task.Enabled = $false
}

function Invoke-Powercfg {
    powercfg @args | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "powercfg $($args -join ' ') ended with exit code $LASTEXITCODE" }
}

if ($ShopMode -cne 'optimize') { Exit-Unchanged 'choice' 'it must be optimize' }
# The port is required: in a policy, a site without one means any port. No wildcards and no path.
$wrong = @($sites | Where-Object {
    $_.Length -gt 100 -or $_ -cnotmatch '^https://[a-z0-9-]+(\.[a-z0-9-]+)*:[1-9][0-9]{0,4}\z' -or
    [int]($_ -replace '^.*:') -gt 65535
})
if ($wrong.Count -or $sites.Count -gt 5) { Exit-Unchanged 'sites' 'it takes up to 5 addresses like https://host:port' }

# --- 1. The snapshot: all of it, or nothing is changed ---
try {
    # Never left allowed without an OK, and never removed silently: the shop's app may need it
    $conflicts = @(Get-SiteConflicts)
    if ($conflicts.Count) {
        throw ("$($conflicts.Count) site(s) in the policy lists were not given to this run or may be blocked: tell " +
            "the owner (the skill's check shows them). $(($conflicts | ForEach-Object { $_.path } | Select-Object -Unique) -join ', ')")
    }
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
        tasks = @(Get-OneDriveTasks)
        allowedSites = @(Get-Sites 'Allowed')
        blockedSites = @(Get-Sites 'Blocked')
        activeScheme = $active
        power = @(foreach ($scheme in $active, $high) { foreach ($which in $idle.Keys) { foreach ($ac in $true, $false) {
            @{ scheme = $scheme; setting = $which; ac = $ac
               seconds = [ShopPcSystem]::PowerValue($scheme, $idle[$which][0], $idle[$which][1], $ac) }
        } } })
        hiberfil = (Test-Path -LiteralPath $hiberfil)
        animations = @(foreach ($item in $animations) {
            @{ action = $item[0]; name = $item[1]; on = [ShopPcSystem]::Animation($item[0]) }
        })
    }
    $file = Save-Snapshot 'optimize' $snapshot
} catch { Exit-Unchanged 'snapshot' $_ }
"snapshot: $file"

# --- 2. Apply ---
Invoke-Apply 'power plan: High performance' { Invoke-Powercfg /setactive $high }
foreach ($which in $idle.Keys) {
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
    Invoke-Apply "task $($task.path)" { Disable-OneDriveTask $task.path }
}
Set-RegValues $values
foreach ($item in $animations) { Invoke-Apply "$($item[1])" { [ShopPcSystem]::AnimationOff($item[0]) } }
Restart-Explorer

# --- 3. Read back, then print ---
Write-Result 'power plan: High performance' {
    $now = [ShopPcSystem]::ActiveScheme()
    if ($now -ne $high) { "the active plan is $now" }
}
foreach ($which in $idle.Keys) {
    foreach ($source in 'ac', 'dc') {
        Write-Result "$which-timeout-$source" {
            $now = [ShopPcSystem]::PowerValue([ShopPcSystem]::ActiveScheme(), $idle[$which][0], $idle[$which][1], ($source -eq 'ac'))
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
    Write-Result "task $($task.path)" {
        foreach ($one in @(Get-OneDriveTasks | Where-Object { $_.path -eq $task.path })) {
            if ($one.enabled -or $one.state -ne 1) { "enabled is $($one.enabled), state $($one.state)" }  # 1 = disabled
        }
    }
}
Write-RegResults $values
Write-Result 'allowed notification sites' {
    if (@(Get-SiteConflicts).Count) { 'a policy list now has another site, or a blocked one' }
    $all = @(Get-Sites 'Allowed')
    foreach ($key in $allowKeys) {
        $now = @($all | Where-Object { $_.path -eq $key } | ForEach-Object { $_.value })
        if (@($sites | Where-Object { $now -cnotcontains $_ }).Count) { 'one is missing' }
    }
} "ok allowed notification sites: $($sites.Count) allowed site(s)"
foreach ($item in $animations) {
    Write-Result "$($item[1])" { if ([ShopPcSystem]::Animation($item[0])) { 'it is still on' } }
}
Write-ExplorerResult

# Information only: it cannot fail the run, but it says when it could not be read
try {
    $cpu = (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average
    $free = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1KB)
    "info: cpu $cpu %, free RAM $free MB"
} catch { "info: cpu and RAM could not be read: $($_.Exception.Message)" }

Exit-WithResult
