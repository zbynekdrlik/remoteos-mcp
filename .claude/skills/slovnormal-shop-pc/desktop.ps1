# Shop PC, in the signed-in user's session: the keyboard, or a black background with the shop code ($ShopText,
# '' = the computer's name in lower case). Sent after settings-lib.ps1 (the contract) by run-settings.sh.
# ASCII only (Windows PowerShell 5.1).
$sk = '041B:0000041B'
$en = '0409:00000409'
$toggle = 'HKCU:\Keyboard Layout\Toggle'
$preload = 'HKCU:\Keyboard Layout\Preload'
$signInPreload = 'Registry::HKEY_USERS\.DEFAULT\Keyboard Layout\Preload'
$desktopKey = 'HKCU:\Control Panel\Desktop'
$spotlightKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\DesktopSpotlight\Settings'

$unknown = 'The cause is unknown: it can be a slideshow, one background per screen, or a Spotlight this script does not recognise. Ask the owner'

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

function Test-SpotlightPicture([string]$Path) {
    # Is it in one of the two folders measured with Windows Spotlight (Windows 10 22H2)? Registry values do not
    # count: BackgroundType was absent there, and EnabledState can be a leftover.
    if (-not $Path) { return $false }
    try { $full = [IO.Path]::GetFullPath($Path) } catch { return $false }
    $name = 'MicrosoftWindows\.Client\.CBS_[^\\]+'
    foreach ($place in @(
            @([Environment]::GetFolderPath('LocalApplicationData'), "Packages\\$name\\LocalCache\\Microsoft\\IrisService"),
            @([Environment]::GetFolderPath('Windows'), "SystemApps\\$name\\DesktopSpotlight\\Assets\\Images"))) {
        if ($place[0] -and $full -match ('^' + [regex]::Escape($place[0].TrimEnd('\')) + '\\' + $place[1] + '\\.*[^\\]\z')) { return $true }
    }
    return $false
}

function Save-OldBackground([string]$Folder) {
    # -> what the snapshot keeps. A path is not enough: the file can be replaced later, and Windows overwrites
    # its own copy (Transcoded*).
    $current = [ShopPcDesktop]::Wallpaper()
    $spotlight = Test-SpotlightPicture $current
    $api = @{}
    foreach ($one in @('status', { [ShopPcDesktop]::SlideshowStatus() }), @('perScreen', { , [ShopPcDesktop]::MonitorWallpapers() })) {
        # Not measured with Spotlight on: there the answers are only kept
        try { $api[$one[0]] = & $one[1] } catch {
            $api[$one[0]] = "error: $($_.Exception.Message)"
            if (-not $spotlight) { throw "Windows cannot say which background it shows ($($_.Exception.Message)). $unknown" }
        }
    }
    $screens = @($api['perScreen'] | Sort-Object -Unique)  # any case
    if ($spotlight -and "$($api['perScreen'])" -like 'error: *') { $screens = @() }
    $used = @(@($current) + $screens | Where-Object { $_ } | Select-Object -Unique)
    $missing = @($used | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) })
    if (-not $spotlight) {
        if ($api['status'] -band 2) { throw "Windows reports a changing background (status $($api['status'])). $unknown" }
        if ($screens.Count -gt 1) { throw "the screens have different backgrounds. $unknown" }
        # Nothing proves that a Transcoded* file is a copy of it: it can be left from an older picture
        if ($missing.Count) { throw "the old picture is missing. $unknown" }
    }
    $themes = Join-Path $env:APPDATA 'Microsoft\Windows\Themes'
    if (Test-Path -LiteralPath $themes) {
        $used += @(Get-ChildItem -LiteralPath $themes -Filter 'Transcoded*' -File -Force | ForEach-Object { $_.FullName })
    }
    $images = @(foreach ($source in @($used | Select-Object -Unique)) {
        if ($missing -contains $source) { continue }
        try {
            if ((New-Object IO.FileInfo $source).Length -gt 100MB) { throw "the old picture $source is larger than 100 MB" }
            $bytes = [IO.File]::ReadAllBytes($source)
        } catch { if ($spotlight) { continue } else { throw } }
        $copy = Join-Path $Folder ((Get-NewName 'background') + '.img')
        Save-ProtectedFile $copy $bytes $false
        @{ source = $source; copy = $copy; bytes = $bytes.Length }
    })
    $api['perScreen'] = @($api['perScreen'] | ForEach-Object { "$_" })  # plain, for 5.1's JSON
    $mode = 'picture'
    if ($spotlight) { $mode = 'spotlight' } elseif (-not $current) { $mode = 'none' }
    return @{ mode = $mode; wallpaper = $current; api = $api; images = $images }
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
[StructLayout(LayoutKind.Sequential)] struct ShopPcRect { public int Left, Top, Right, Bottom; }
// The documented desktop wallpaper API. The order of the methods is the interface. One without parameters here
// is never called: it only keeps its place.
[ComImport, Guid("B92B56A9-8B55-4E14-9A89-0199BBB6F93B"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IDesktopWallpaper {
  void SetWallpaper();
  [PreserveSig] int GetWallpaper([MarshalAs(UnmanagedType.LPWStr)] string monitor, [MarshalAs(UnmanagedType.LPWStr)] out string path);
  void GetMonitorDevicePathAt(uint index, [MarshalAs(UnmanagedType.LPWStr)] out string monitor);
  void GetMonitorDevicePathCount(out uint count);
  [PreserveSig] int GetMonitorRECT([MarshalAs(UnmanagedType.LPWStr)] string monitor, out ShopPcRect rect);
  void SetBackgroundColor(); void GetBackgroundColor(); void SetPosition(); void GetPosition();
  void SetSlideshow(); void GetSlideshow(); void SetSlideshowOptions(); void GetSlideshowOptions(); void AdvanceSlideshow();
  void GetStatus(out int status);
}
[ComImport, Guid("C2CF3110-460E-4fc1-B9D0-8A1C0C9CC4BD")] class DesktopWallpaperClass { }
public static class ShopPcDesktop {
  // 1 = slideshows are possible, 2 = one is set, 4 = off in a remote session
  public static int SlideshowStatus() { int s; ((IDesktopWallpaper)new DesktopWallpaperClass()).GetStatus(out s); return s; }
  // One per attached monitor, "" = no picture
  public static string[] MonitorWallpapers() {
    IDesktopWallpaper w = (IDesktopWallpaper)new DesktopWallpaperClass(); uint n; w.GetMonitorDevicePathCount(out n);
    var all = new System.Collections.Generic.List<string>();
    for (uint i = 0; i < n; i++) {
      string monitor, path; ShopPcRect rect; w.GetMonitorDevicePathAt(i, out monitor);
      if (w.GetMonitorRECT(monitor, out rect) != 0) continue; // a monitor that is not attached now
      int r = w.GetWallpaper(monitor, out path); if (r != 0) Marshal.ThrowExceptionForHR(r < 0 ? r : unchecked((int)0x80004005));
      all.Add(path ?? ""); }
    return all.ToArray(); }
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
        if (Test-Path -LiteralPath $spotlightKey) { $values += , @($spotlightKey, 'EnabledState', 0) }
        $screen = [ShopPcDesktop]::ScreenSize()
        # Both folders, the new image and the copies come first: if one fails, no setting is changed
        $folder = Get-ProtectedFolder 'remoteos-shop-pc-wallpaper' $true
        $old = Save-OldBackground (Get-SnapshotFolder)
        # A new name each time, so no earlier background is overwritten
        $image = Join-Path $folder ((Get-NewName 'background') + '.png')
        $bytes = New-Background $screen[0] $screen[1] $ShopText
        Save-ProtectedFile $image $bytes $true
        $snapshot = [ordered]@{
            format = 1
            mode = $old.mode  # with spotlight, this and the registry values below are the state to go back to
            exactPictureMayNotBeRestorable = ($old.mode -ceq 'spotlight')
            wallpaper = $old.wallpaper
            desktopApi = $old.api
            desktopColor = [ShopPcDesktop]::DesktopColor()
            images = @($old.images)
            newImage = $image
            registry = @(
                foreach ($item in $values) { Get-RegValue $item[0] $item[1] }
                if (-not (Test-Path -LiteralPath $spotlightKey)) { Get-RegValue $spotlightKey 'EnabledState' }
                Get-RegValue $desktopKey 'Wallpaper'
            )
        }
        $file = Save-Snapshot 'background' $snapshot
    } catch { Exit-Unchanged 'snapshot' $_ }
    "snapshot: $file"
    "text: $ShopText, $($screen[0])x$($screen[1])"
    if ($old.mode -ceq 'spotlight') {
        'NOTE: the background was Windows Spotlight. Its registry values are saved; the exact picture may not be restorable.'
    }

    Set-RegValues $values
    Invoke-Apply 'desktop color' { [ShopPcDesktop]::SetDesktopColorBlack() }
    Invoke-Apply 'wallpaper' { [ShopPcDesktop]::SetWallpaper($image) }
    Restart-Explorer

    Write-Result 'image' {
        Get-RightsProblem ([IO.File]::GetAccessControl($image)) $true
        if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($image)) -cne [Convert]::ToBase64String($bytes)) {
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
