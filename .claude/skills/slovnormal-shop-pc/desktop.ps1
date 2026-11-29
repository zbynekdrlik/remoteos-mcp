# Shop PC, in the signed-in user's session: the keyboard ($ShopMode 'keyboard'), or a black background with the
# shop code on it ($ShopMode 'background', $ShopText = the text, '' = the computer's name in lower case). Sent
# after settings-lib.ps1, which holds the contract: run-settings.sh <machine> keyboard | background [text].
# ASCII only (Windows PowerShell 5.1).
$sk = '041B:0000041B'
$en = '0409:00000409'
$toggle = 'HKCU:\Keyboard Layout\Toggle'
$preload = 'HKCU:\Keyboard Layout\Preload'
$signInPreload = 'Registry::HKEY_USERS\.DEFAULT\Keyboard Layout\Preload'
$desktopKey = 'HKCU:\Control Panel\Desktop'
$spotlight = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\DesktopSpotlight\Settings'

function Get-Languages {
    # Plain copies: the script changes the real objects' lists later
    foreach ($language in (Get-WinUserLanguageList)) {
        @{ tag = "$($language.LanguageTag)"; inputMethods = @(foreach ($tip in $language.InputMethodTips) { "$tip" }) }
    }
}

function Get-InputOverride { "$((Get-WinDefaultInputMethodOverride).InputMethodTip)" }

function Get-DisplayLanguage {
    # What decides it: the override, else the preferred list. Compared before and after, never changed.
    $preferred = Get-RegValue $desktopKey 'PreferredUILanguages'
    return "override '$(Get-WinUILanguageOverride)', preferred '$($preferred.value -join ',')'"
}

function Test-Link([string]$Path) {
    # A path that exists but cannot be read is an error, not "no link"
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    return [bool]([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint)
}

function Get-WriteProblem([string]$Path) {
    # -> nothing when only Administrators and SYSTEM own it and can write to it, and Users can read it
    $sid = [Security.Principal.SecurityIdentifier]
    $admins = 'S-1-5-18', 'S-1-5-32-544'
    $readable = $false
    $acl = Get-Acl -LiteralPath $Path
    if ($admins -notcontains $acl.GetOwner($sid).Value) { "$Path has another owner" }
    foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
        $who = $rule.IdentityReference.Value
        if ($rule.AccessControlType -ne 'Allow' -or $admins -contains $who) { continue }
        $read = [Security.AccessControl.FileSystemRights]'ReadAndExecute, Synchronize'
        if ($who -ne 'S-1-5-32-545' -or ([int64]$rule.FileSystemRights -band -bnot [int64]$read) -ne 0) {
            "$Path gives $who $($rule.FileSystemRights)"
        } else { $readable = $true }
    }
    if (-not $readable) { "Users cannot read $Path" }
}

function Protect-Folder([string]$Path) {
    # Any account may create a folder in ProgramData, so an existing one is taken over, and a link is refused
    if (Test-Link $Path) { throw "$Path is a link" }
    [void][IO.Directory]::CreateDirectory($Path)
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($grant in @('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @('S-1-5-32-545', 'ReadAndExecute')) {
        $who = New-Object Security.Principal.SecurityIdentifier $grant[0]
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            $who, $grant[1], 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
    if (Test-Link $Path) { throw "$Path is a link" }
}

function New-Background([int]$Width, [int]$Height, [string]$Text) {
    # -> the PNG's bytes: black, the text centered, as large as fits in 80 % of the width and 20 % of the height
    Add-Type -AssemblyName System.Drawing
    $bitmap = New-Object Drawing.Bitmap $Width, $Height
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $brush = New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(225, 225, 225))
    $format = New-Object Drawing.StringFormat
    $stream = New-Object IO.MemoryStream
    $font = $null
    try {
        $graphics.Clear([Drawing.Color]::Black)
        $graphics.TextRenderingHint = 'AntiAliasGridFit'
        $format.Alignment = 'Center'
        $format.LineAlignment = 'Center'
        $format.FormatFlags = 'NoWrap'
        $font = New-Object Drawing.Font('Segoe UI', [single]100, [Drawing.FontStyle]::Regular, [Drawing.GraphicsUnit]::Pixel)
        $at100 = $graphics.MeasureString($Text, $font)
        $size = [math]::Floor(100 * [math]::Min(0.8 * $Width / $at100.Width, 0.2 * $Height / $at100.Height))
        $font.Dispose()
        $font = New-Object Drawing.Font('Segoe UI', [single]$size, [Drawing.FontStyle]::Regular, [Drawing.GraphicsUnit]::Pixel)
        $area = New-Object Drawing.RectangleF 0, 0, $Width, $Height
        $graphics.DrawString($Text, $font, $brush, $area, $format)
        $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
        return , $stream.ToArray()
    } finally {
        foreach ($one in $font, $stream, $format, $brush, $graphics, $bitmap) { if ($one) { $one.Dispose() } }
    }
}

if (('keyboard', 'background') -cnotcontains $ShopMode) { Exit-Unchanged 'choice' 'it must be keyboard or background' }
if ($ShopText -and ($ShopMode -cne 'background' -or $ShopText -cnotmatch '^[A-Za-z0-9-]{1,15}\z')) {
    Exit-Unchanged 'text' 'only the background takes one: up to 15 letters, digits and dashes'
}

if ($ShopMode -ceq 'keyboard') {
    $values = @(
        # Left Alt+Shift switches the language, nothing switches the layout; Win+Space always works
        @($toggle, 'Hotkey', '1', 'String'),
        @($toggle, 'Language Hotkey', '1', 'String'),
        @($toggle, 'Layout Hotkey', '3', 'String')
    )
    try {
        $old = @(Get-Languages)
        $display = Get-DisplayLanguage
        $snapshot = [ordered]@{
            format = 1
            languages = $old
            inputOverride = Get-InputOverride
            uiLanguageOverride = "$(Get-WinUILanguageOverride)"
            registry = @(
                foreach ($item in $values) { Get-RegValue $item[0] $item[1] }
                Get-RegValue $preload '1'
                Get-RegValue $signInPreload '1'
                Get-RegValue $desktopKey 'PreferredUILanguages'
            )
        }
    } catch { Exit-Unchanged 'snapshot' $_ }
    if (-not $old.Count -or $old[0].tag -notmatch '^sk(-SK)?$') {
        Exit-Unchanged 'first language' ('Slovak is not first in the language list. Moving it there could change ' +
            'the display language: ask the owner')
    }
    try { $file = Save-Snapshot 'keyboard' $snapshot } catch { Exit-Unchanged 'snapshot' $_ }
    "snapshot: $file"

    Invoke-Apply 'language list' {
        $current = @(foreach ($language in (Get-WinUserLanguageList)) { $language })
        $list = New-WinUserLanguageList -Language 'en-US'
        $english = $list[0]
        $list.Clear()
        foreach ($language in $current) {
            if ($language.LanguageTag -eq 'en-US') { $english = $null }
            $list.Add($language)
        }
        if ($english) { $list.Add($english) }
        [void]$list[0].InputMethodTips.Remove($sk)
        $list[0].InputMethodTips.Insert(0, $sk)
        foreach ($language in $list) {
            if ($language.LanguageTag -eq 'en-US' -and -not $language.InputMethodTips.Contains($en)) {
                $language.InputMethodTips.Add($en)
            }
        }
        # Its warning is about a changed display language: the read-back below checks that it was not
        Set-WinUserLanguageList -LanguageList $list -Force -WarningAction SilentlyContinue
    }
    Invoke-Apply 'default input' { Set-WinDefaultInputMethodOverride -InputTip $sk }
    Set-RegValues $values

    Write-Result 'language list' {
        $now = @(Get-Languages)
        $wanted = @($old | ForEach-Object { $_.tag })
        if ($wanted -notcontains 'en-US') { $wanted += 'en-US' }
        $tags = @($now | ForEach-Object { $_.tag })
        if (($tags -join ' ') -ne ($wanted -join ' ')) { "it is $($tags -join ' ')" }
        if (-not $now.Count -or $now[0].inputMethods[0] -ne $sk) { "the first keyboard is not $sk" }
        foreach ($language in $now) {
            if ($language.tag -eq 'en-US' -and $language.inputMethods -notcontains $en) { "en-US has no $en" }
            foreach ($before in $old) {
                if ($before.tag -ne $language.tag) { continue }
                foreach ($tip in $before.inputMethods) {
                    if ($language.inputMethods -notcontains $tip) { "$($language.tag) lost $tip" }
                }
            }
        }
    }
    Write-Result 'default input' {
        $now = Get-InputOverride
        if ($now -ne $sk) { "it is '$now'" }
    }
    Write-Result 'display language unchanged' {
        $now = Get-DisplayLanguage
        if ($now -cne $display) { "it was $display and is $now" }
    }
    Write-RegResults $values
    Write-Result 'keyboard Preload 1' {
        # Windows writes it a moment after the list
        for ($try = 0; $try -lt 15; $try++) {
            $now = "$((Get-RegValue $preload '1').value)"
            if ($now -eq '0000041b') { return }
            Start-Sleep 1
        }
        "it is '$now'"
    }
    Write-Result 'sign-in screen keyboard read' {
        $script:signIn = Get-RegValue $signInPreload '1'
        if (-not $script:signIn.exists) { 'it is absent' }
    }
    "info: sign-in screen keyboard: $($signIn.value)"
    if ($signIn.value -ne '0000041b') { 'WARNING: the sign-in screen does not start with the Slovak keyboard. Tell the owner.' }
    Exit-WithResult
}

if ($ShopMode -ceq 'background') {
    $folder = Join-Path $env:ProgramData 'remoteos-shop-background'
    $image = Join-Path $folder 'background.png'
    if (-not $ShopText) { $ShopText = $env:COMPUTERNAME.ToLowerInvariant() }
    $values = @(
        @($desktopKey, 'WallpaperStyle', '10', 'String'),
        @($desktopKey, 'TileWallpaper', '0', 'String'),
        @('HKCU:\Control Panel\Colors', 'Background', '0 0 0', 'String'),  # under the image, and if it is lost
        @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Wallpapers', 'BackgroundType', 0),  # a picture
        @('HKCU:\Software\Policies\Microsoft\Windows\CloudContent', 'DisableSpotlightCollectionOnDesktop', 1)
    )
    try {
        if (-not ('ShopPcDesktop' -as [type])) {
            Add-Type -TypeDefinition @'
using System; using System.ComponentModel; using System.Runtime.InteropServices; using System.Text;
public static class ShopPcDesktop {
  [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool SystemParametersInfoW(uint action, uint param, string path, uint flags);
  [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern bool SystemParametersInfoW(uint action, uint param, StringBuilder path, uint flags);
  [DllImport("user32.dll")] static extern uint GetSysColor(int index);
  [DllImport("user32.dll", SetLastError=true)] static extern bool SetSysColors(int count, int[] index, uint[] color);
  [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr window);
  [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr window, IntPtr dc);
  [DllImport("gdi32.dll")] static extern int GetDeviceCaps(IntPtr dc, int index);
  static void Need(bool ok) { if (!ok) throw new Win32Exception(Marshal.GetLastWin32Error()); }
  // DESKTOPHORZRES, DESKTOPVERTRES: the primary screen's real pixels, whatever the display scaling
  public static int[] ScreenSize() {
    IntPtr dc = GetDC(IntPtr.Zero); if (dc == IntPtr.Zero) throw new InvalidOperationException("no screen");
    int[] size = { GetDeviceCaps(dc, 118), GetDeviceCaps(dc, 117) }; ReleaseDC(IntPtr.Zero, dc);
    if (size[0] < 1 || size[1] < 1) throw new InvalidOperationException("no screen size");
    return size; }
  public static string Wallpaper() { StringBuilder p = new StringBuilder(520); Need(SystemParametersInfoW(0x73, 520, p, 0)); return p.ToString(); }
  public static void SetWallpaper(string path) { Need(SystemParametersInfoW(0x14, 0, path, 3)); }
  public static int DesktopColor() { return (int)GetSysColor(1); }
  public static void SetDesktopColorBlack() { Need(SetSysColors(1, new int[] { 1 }, new uint[] { 0 })); }
}
'@
        }
        # Only where Windows has the key: a missing one means there is nothing to turn off
        if (Test-Path -LiteralPath $spotlight) { $values += , @($spotlight, 'EnabledState', 0) }
        $screen = [ShopPcDesktop]::ScreenSize()
        $snapshot = [ordered]@{
            format = 1
            wallpaper = [ShopPcDesktop]::Wallpaper()
            desktopColor = [ShopPcDesktop]::DesktopColor()
            imageExisted = (Test-Path -LiteralPath $image)
            registry = @(
                foreach ($item in $values) { Get-RegValue $item[0] $item[1] }
                if (-not (Test-Path -LiteralPath $spotlight)) { Get-RegValue $spotlight 'EnabledState' }
                Get-RegValue $desktopKey 'Wallpaper'
            )
        }
        $file = Save-Snapshot 'background' $snapshot
    } catch { Exit-Unchanged 'snapshot' $_ }
    "snapshot: $file"
    "text: $ShopText, $($screen[0])x$($screen[1])"

    $bytes = $null
    Invoke-Apply 'image' {
        $script:bytes = New-Background $screen[0] $screen[1] $ShopText
        Protect-Folder $folder
        # A file that is already there may be somebody else's (or a link): it goes, and a new one is made
        if (Test-Path -LiteralPath $image) { [IO.File]::Delete($image) }
        $stream = New-Object IO.FileStream($image, [IO.FileMode]::CreateNew)
        try { $stream.Write($script:bytes, 0, $script:bytes.Length) } finally { $stream.Dispose() }
        $acl = New-Object Security.AccessControl.FileSecurity  # only the owner is written; the rights are the folder's
        $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
        [IO.File]::SetAccessControl($image, $acl)
    }
    Set-RegValues $values
    Invoke-Apply 'desktop color' { [ShopPcDesktop]::SetDesktopColorBlack() }
    if (-not $applyErrors.ContainsKey('image')) { Invoke-Apply 'wallpaper' { [ShopPcDesktop]::SetWallpaper($image) } }
    Restart-Explorer

    Write-Result 'image' {
        if (-not (Test-Path -LiteralPath $image)) { 'the file is missing'; return }
        foreach ($path in $folder, $image) {
            if (Test-Link $path) { "$path is a link" }
            Get-WriteProblem $path
        }
        $saved = [IO.File]::ReadAllBytes($image)
        if (-not $script:bytes -or [Convert]::ToBase64String($saved) -cne [Convert]::ToBase64String($script:bytes)) {
            'the file is not the image that was drawn'
        }
    }
    Write-Result 'wallpaper' {
        $now = [ShopPcDesktop]::Wallpaper()
        if ($now -ne $image) { "it is '$now'" }
    }
    Write-Result 'desktop color' {
        $now = [ShopPcDesktop]::DesktopColor()
        if ($now -ne 0) { "it is $now" }
    }
    Write-RegResults $values
    Write-ExplorerResult
    Exit-WithResult
}
