# Shop PC, in the signed-in user's session: a black background with the shop code ($ShopText, '' = the
# computer's name in lower case). Sent after settings-lib.ps1 (the contract) by run-settings.sh.
# ASCII only (Windows PowerShell 5.1).
$desktopKey = 'HKCU:\Control Panel\Desktop'
$spotlightKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\DesktopSpotlight\Settings'
$themes = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'Microsoft\Windows\Themes'

$unknown = 'The cause is unknown: it can be a slideshow, one background per screen, or a Spotlight this script does not recognise. Ask the owner'

function Get-PictureKind([string]$Path) {
    # The Spotlight folders are the two measured with Windows Spotlight (Windows 10 22H2). Links are not resolved.
    if (-not $Path) { return 'empty' }
    try { $full = [IO.Path]::GetFullPath($Path) } catch { return 'ordinary picture' }
    if ($full -eq (Join-Path $themes 'TranscodedWallpaper')) { return 'TranscodedWallpaper' }
    $name = 'MicrosoftWindows\.Client\.CBS_[^\\]+'
    foreach ($place in @(
            @([Environment]::GetFolderPath('LocalApplicationData'), "Packages\\$name\\LocalCache\\Microsoft\\IrisService"),
            @([Environment]::GetFolderPath('Windows'), "SystemApps\\$name\\DesktopSpotlight\\Assets\\Images"))) {
        if ($place[0] -and $full -match ('^' + [regex]::Escape($place[0].TrimEnd('\')) + '\\' + $place[1] + '\\.*[^\\]\z')) {
            return 'Spotlight folder'
        }
    }
    return 'ordinary picture'
}

function Test-SamePicture([string]$One, [string]$Other) {
    if (-not $One -or -not $Other) { return ($One -eq $Other) }
    try { return ([IO.Path]::GetFullPath($One) -eq [IO.Path]::GetFullPath($Other)) } catch { return ($One -eq $Other) }
}

function Save-OldBackground([string]$Folder) {
    # -> what the snapshot keeps. A path is not enough: the file can be replaced later, and Windows overwrites
    # its own copy (Transcoded*). A refusal names the kinds of the two paths, never the paths.
    $hkcu = [Environment]::ExpandEnvironmentVariables("$((Get-RegValue $desktopKey 'Wallpaper').value)")
    $current = [ShopPcDesktop]::Wallpaper()
    $hkcuKind = Get-PictureKind $hkcu
    $spiKind = Get-PictureKind $current
    $kinds = "HKCU: $hkcuKind, SPI: $spiKind"
    # Only HKCU was measured with Spotlight on, so it must match. SPI was not: it can agree, be empty or be
    # Windows' own copy. Registry signs do not count: BackgroundType was absent there, EnabledState can be old.
    $spotlight = $hkcuKind -ceq 'Spotlight folder' -and $spiKind -cne 'ordinary picture'
    $api = @{}
    foreach ($one in @('status', { [ShopPcDesktop]::SlideshowStatus() }), @('perScreen', { , [ShopPcDesktop]::MonitorWallpapers() })) {
        # Not measured with Spotlight on either: there the answers are only kept
        try { $api[$one[0]] = & $one[1] } catch {
            $api[$one[0]] = "error: $($_.Exception.Message)"
            if (-not $spotlight) { throw "Windows cannot say which background it shows ($($_.Exception.Message)). $kinds. $unknown" }
        }
    }
    $screens = @($api['perScreen'] | Sort-Object -Unique)  # any case
    if ($spotlight -and "$($api['perScreen'])" -like 'error: *') { $screens = @() }
    $shown = @(@($current) + $screens | Where-Object { $_ })
    if (-not $spotlight) {
        if ($api['status'] -band 2) { throw "Windows reports a changing background (status $($api['status'])). $kinds. $unknown" }
        if ($screens.Count -gt 1) { throw "the screens have different backgrounds. $kinds. $unknown" }
        # Nothing proves that a Transcoded* file is a copy of it: it can be left from an older picture
        if (@($shown | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) }).Count) {
            throw ("the old picture is missing, so it cannot be restored. $kinds. $unknown. With the owner's OK, an " +
                'ordinary picture or a solid colour is set in Windows; then run this again')
        }
    }
    $sources = @($shown + $hkcu | Where-Object { $_ })
    if (Test-Path -LiteralPath $themes) {
        $sources += @(Get-ChildItem -LiteralPath $themes -Filter 'Transcoded*' -File -Force | ForEach-Object { $_.FullName })
    }
    $images = @()
    $notCopied = @()
    foreach ($source in @($sources | Select-Object -Unique)) {
        $problem = ''
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { $problem = 'missing' } else {
            try {
                if ((New-Object IO.FileInfo $source).Length -gt 100MB) { $problem = 'larger than 100 MB' }
                else { $bytes = [IO.File]::ReadAllBytes($source) }
            } catch { $problem = "could not be read ($($_.Exception.GetBaseException().GetType().Name))" }
            if ($problem -and -not $spotlight) { throw "an old picture cannot be copied: $problem. $kinds" }
        }
        if ($problem) {
            $notCopied += @{ source = $source; reason = $problem }
            continue
        }
        $copy = Join-Path $Folder ((Get-NewName 'background') + '.img')
        Save-ProtectedFile $copy $bytes $false
        $images += @{ source = $source; copy = $copy; bytes = $bytes.Length }
    }
    $api['perScreen'] = @($api['perScreen'] | ForEach-Object { "$_" })  # plain, for 5.1's JSON
    $mode = 'picture'
    if ($spotlight) { $mode = 'spotlight' }
    elseif (-not (Test-SamePicture $hkcu $current)) { $mode = 'uncertain' }  # which one was shown is not known
    elseif (-not $current) { $mode = 'none' }
    return @{ mode = $mode; hkcu = $hkcu; wallpaper = $current; kinds = $kinds; api = $api; images = $images; notCopied = $notCopied }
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

if ($ShopMode -cne 'background') { Exit-Unchanged 'choice' 'it must be background' }
if ($ShopText -and $ShopText -cnotmatch '^[A-Za-z0-9-]{1,15}\z') {
    Exit-Unchanged 'text' 'it takes up to 15 letters, digits and dashes'
}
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
        exactPictureMayNotBeRestorable = ('spotlight', 'uncertain' -ccontains $old.mode -or @($old.notCopied).Count -gt 0)
        wallpaperHkcu = $old.hkcu
        wallpaper = $old.wallpaper  # SPI_GETDESKWALLPAPER
        kinds = $old.kinds
        desktopApi = $old.api
        desktopColor = [ShopPcDesktop]::DesktopColor()
        images = @($old.images)
        notCopied = @($old.notCopied)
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
    'NOTE: recognised as Windows Spotlight by its folder (links are not resolved). Its registry values are saved; the exact picture may not be restorable. A slideshow from that folder looks the same and cannot be restored.'
}
if ($old.mode -ceq 'uncertain') {
    "NOTE: the two sources disagree ($($old.kinds)), so the old background is uncertain. What each one says is saved; the exact picture may not be restorable."
}
if (@($old.notCopied).Count) {
    "WARNING: $(@($old.notCopied).Count) old picture(s) could not be copied: $((@($old.notCopied) | ForEach-Object { $_.reason }) -join ', '). The snapshot has their paths; the exact picture may not be restorable."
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
