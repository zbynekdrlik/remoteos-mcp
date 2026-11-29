"""The shop PC skill's keyboard.ps1 and background.ps1 (#141) in Windows PowerShell 5.1: the keyboard, and the black
background with the shop code.

The registry is below a key of the test's own; the language cmdlets, the native calls and explorer are
fakes. Real: the drawing, the protected folder, and two tests of what the fakes stand for.
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import secrets
import shutil
import subprocess
import winreg

import pytest
from PIL import Image
from shop_pc_harness import (
    native_class,
    powershell,
    q,
    read_values,
    redirect,
    settings_script,
    write_values,
)

from remoteos.platform.command import powershell_argv

SK, EN = "041B:0000041B", "0409:00000409"

FAKES = r"""
Add-Type -TypeDefinition @'
using System;
public static class ShopPcDesktop {
  public static string Path = @"OLDPICTURE"; public static int Color = 255; public static bool Ignore = false;
  public static int[] Size = new int[] { 1280, 720 };
  public static int[] ScreenSize() { return Size; }
  public static string Wallpaper() { return Path; }
  public static void SetWallpaper(string p) { if (!Ignore) Path = p; }
  public static int Slideshow = 0; public static string[] Monitors = new string[] { @"OLDPICTURE" };
  public static bool Broken = false, MonitorsBroken = false;
  public static int SlideshowStatus() { if (Broken) throw new Exception("no shell"); return Slideshow; }
  public static string[] MonitorWallpapers() {
    if (MonitorsBroken) throw new Exception("no monitors"); return Monitors; }
  public static int DesktopColor() { return Color; }
  public static void SetDesktopColorBlack() { if (!Ignore) Color = 0; }
}
'@
function Lang($Tag, [string[]]$Tips) {
    $t = New-Object 'Collections.Generic.List[string]'; foreach ($x in $Tips) { $t.Add($x) }
    [pscustomobject]@{ LanguageTag = $Tag; InputMethodTips = $t } }
$global:Langs = New-Object 'Collections.Generic.List[object]'
$global:Langs.Add((Lang 'sk' @('041B:0001041B', '041B:0000041B')))
$global:Langs.Add((Lang 'de-DE' @('0407:00000407')))
$global:Override = ''; $global:Ui = ''; $global:Ran = @()
function Get-WinUserLanguageList { , $global:Langs }
function New-WinUserLanguageList { param($Language)
    $l = New-Object 'Collections.Generic.List[object]'
    if ($Language -eq 'en-US') { $l.Add((Lang 'en-US' @('0409:00000409'))) } else { $l.Add((Lang $Language @())) }
    , $l }
function Set-WinUserLanguageList { param($LanguageList, [switch]$Force, $WarningAction)
    $global:Ran += 'list'; $global:Langs = $LanguageList
    Set-ItemProperty 'ROOT\HKCU\Keyboard Layout\Preload' '1' '0000041b' }
function Get-WinDefaultInputMethodOverride {
    if ($global:Override) { [pscustomobject]@{ InputMethodTip = $global:Override } } }
function Set-WinDefaultInputMethodOverride { param($InputTip) $global:Ran += 'override'; $global:Override = $InputTip }
function Get-WinUILanguageOverride { $global:Ui }
$global:Explorer = $true
function Get-Process { param($Name) if ($global:Explorer) { [pscustomobject]@{ Name = 'explorer' } } }
function Stop-Process { param($Name, [switch]$Force)
    if ($Name -ne 'explorer') { throw 'only explorer' }; $global:Explorer = $false }
function Start-Process { param($FilePath) $global:Explorer = $true }
function Start-Sleep { }
"""

TOGGLE = r"HKCU\Keyboard Layout\Toggle"
PRELOAD = r"HKCU\Keyboard Layout\Preload"
DESKTOP = r"HKCU\Control Panel\Desktop"
SPOTLIGHT = r"HKCU\Software\Microsoft\Windows\CurrentVersion\DesktopSpotlight\Settings"


SNAPSHOTS, WALLPAPERS = "remoteos-shop-pc-snapshots", "remoteos-shop-pc-wallpaper"
OLD = b"the old picture \x00\xff" * 500


class Pc:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data = tmp_path / "ProgramData"
        self.data.mkdir()
        self.appdata = tmp_path / "AppData"
        self.themes = self.appdata / "Microsoft" / "Windows" / "Themes"
        self.themes.mkdir(parents=True)
        self.local, self.windows = tmp_path / "Local", tmp_path / "Windows"
        self.picture = tmp_path / "old picture.jpg"
        self.picture.write_bytes(OLD)
        self.hkcu(self.picture)  # the normal state: both sources name the same picture
        self.set(PRELOAD, {"1": ("00000409", winreg.REG_SZ)})
        self.set(r"HKU\.DEFAULT\Keyboard Layout\Preload", {"1": ("0000041b", winreg.REG_SZ)})

    def set(self, path: str, values: dict) -> None:
        full = f"{self.key}\\{path}"
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, full))
        write_values(winreg.HKEY_CURRENT_USER, full, values)

    def get(self, path: str, *names: str) -> dict:
        return read_values(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}", names)

    def exists(self, path: str) -> bool:
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{self.key}\\{path}"))
        except FileNotFoundError:
            return False
        return True

    def run(self, mode: str, breaks: str = "", text: str = "", data: str | None = None,
            as_text: bool = False, name: str = "") -> tuple[int, str]:
        name = name or ("keyboard.ps1" if mode == "keyboard" else "background.ps1")
        script = redirect(settings_script(name, mode, text), self.root)
        roots = {"LocalApplicationData": self.local, "Windows": self.windows, "ApplicationData": self.appdata}
        for name, path in roots.items() if name == "background.ps1" else ():
            assert script.count(f"[Environment]::GetFolderPath('{name}')") == 1
            script = script.replace(f"[Environment]::GetFolderPath('{name}')", q(path))
        fakes = FAKES.replace("ROOT", self.root).replace("OLDPICTURE", str(self.picture)) + breaks + "\n"
        path = self.tmp / "run.ps1"
        path.write_text(fakes + script, encoding="utf-8-sig")
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
        if as_text:  # only the real text counts for the command line's limit
            (self.tmp / "fakes.ps1").write_text(fakes, encoding="utf-8")
            argv = powershell_argv(
                f". ([ScriptBlock]::Create([IO.File]::ReadAllText({q(self.tmp / 'fakes.ps1')})))\n" + script)
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="oem", timeout=180, stdin=subprocess.DEVNULL,
            env={**os.environ, "ProgramData": data or str(self.data)})
        return result.returncode, result.stdout + result.stderr

    def hkcu(self, path) -> None:
        self.set(DESKTOP, {"WallPaper": (str(path), winreg.REG_SZ)})

    def snapshot(self) -> dict:
        [path] = self.data.rglob("*.json")
        return json.loads(path.read_text(encoding="utf-8"))

    @property
    def image(self):
        [path] = (self.data / WALLPAPERS).glob("*.png")
        return path


@pytest.fixture
def pc(tmp_path):
    case = Pc(tmp_path)
    try:
        yield case
    finally:
        powershell(f"$ErrorActionPreference='Stop'; Remove-Item {q(case.root)} -Recurse")


def _failed(out: str, says: str) -> None:
    lines = [line for line in out.splitlines() if line.startswith("FAILED")]
    assert any(says in line for line in lines), out
    assert out.strip().splitlines()[-1].startswith("RESULT: FAILED") and "RESULT: OK" not in out


SHOW = ("\nfunction Show { foreach ($l in $global:Langs) { [Console]::Out.WriteLine("
        "\"LANG $($l.LanguageTag) $($l.InputMethodTips -join ',')\") } }\n"
        "function Get-WinUILanguageOverride { Show; $global:Ui }\n")


# --- the keyboard ---------------------------------------------------------------------------------


def test_the_slovak_keyboard_is_first_english_is_added_and_other_languages_stay(pc):
    code, out = pc.run("keyboard", SHOW)
    assert code == 0 and "RESULT: OK" in out, out
    last = [line for line in out.splitlines() if line.startswith("LANG ")][-3:]
    assert last == [f"LANG sk {SK},041B:0001041B", "LANG de-DE 0407:00000407", f"LANG en-US {EN}"]
    assert pc.get(TOGGLE, "Hotkey", "Language Hotkey", "Layout Hotkey") == {
        "Hotkey": ("1", winreg.REG_SZ), "Language Hotkey": ("1", winreg.REG_SZ), "Layout Hotkey": ("3", winreg.REG_SZ)}
    assert "sign-in screen keyboard: 0000041b" in out and "WARNING" not in out


def test_the_keyboard_snapshot_holds_the_old_state(pc):
    assert pc.run("keyboard")[0] == 0
    snapshot = pc.snapshot()
    assert snapshot["languages"] == [
        {"tag": "sk", "inputMethods": ["041B:0001041B", SK]}, {"tag": "de-DE", "inputMethods": ["0407:00000407"]}]
    assert snapshot["inputOverride"] == "" and snapshot["uiLanguageOverride"] == ""
    entries = {(entry["path"], entry["name"]): entry for entry in snapshot["registry"]}
    assert len(entries) == len(snapshot["registry"])
    assert entries[(f"{pc.root}\\{TOGGLE}", "Hotkey")]["exists"] is False
    assert entries[(f"{pc.root}\\{PRELOAD}", "1")]["value"] == "00000409"  # from before the change
    sign_in = entries[(pc.root + r"\HKU\.DEFAULT\Keyboard Layout\Preload", "1")]
    assert sign_in["value"] == "0000041b"


@pytest.mark.parametrize("first", ["en-US", "de-DE"])
def test_another_first_language_is_refused_because_moving_it_could_change_the_display_language(pc, first):
    code, out = pc.run("keyboard", f"$global:Langs.Insert(0, (Lang '{first}' @('0409:00000409')))\n" + SHOW +
                       "function Set-WinUserLanguageList { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and "display language" in out and "RAN" not in out
    _failed(out, "first")
    assert not pc.exists(TOGGLE)


@pytest.mark.parametrize(("breaks", "says"), [
    ("function Set-WinUserLanguageList { throw 'denied' }\n", "language list"),
    ("function Set-WinUserLanguageList { }\n", "Preload"),
    ("function Set-WinDefaultInputMethodOverride { }\n", "default input"),
    ("function New-ItemProperty { }\n", "Layout Hotkey"),
    ("function Set-WinDefaultInputMethodOverride { param($InputTip) $global:Override = $InputTip; "
     "$global:Ui = 'en-US' }\n", "display language"),
    ("function Set-WinUserLanguageList { param($LanguageList) $LanguageList.RemoveAt(1); "
     "$global:Langs = $LanguageList }\n", "language list"),
])
def test_a_keyboard_setting_that_did_not_stick_is_a_failure(pc, breaks, says):
    code, out = pc.run("keyboard", breaks)
    assert code == 1, out
    _failed(out, says)


def test_another_keyboard_on_the_sign_in_screen_is_a_warning(pc):
    pc.set(r"HKU\.DEFAULT\Keyboard Layout\Preload", {"1": ("00000409", winreg.REG_SZ)})
    code, out = pc.run("keyboard")
    assert code == 0 and "WARNING" in out and "sign-in screen keyboard: 00000409" in out


# --- the background -------------------------------------------------------------------------------


def _check_image(data: bytes, size: tuple[int, int]) -> None:
    image = Image.open(io.BytesIO(data)).convert("RGB")
    width, height = image.size
    assert image.size == size
    for corner in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        assert image.getpixel(corner) == (0, 0, 0)
    box = image.getbbox()  # around everything that is not black
    assert box is not None
    left, top, right, bottom = box
    assert left > width * 0.05 and right < width * 0.95 and bottom - top > min(width, height) * 0.02
    assert abs((left + right) - width) < width * 0.1 and abs((top + bottom) - height) < height * 0.2
    assert max(high for _, high in image.crop(box).getextrema()) > 180


@pytest.mark.parametrize("text", ["", "shop-1", "x" * 15])
def test_the_background_is_drawn_set_and_read_back(pc, text):
    pc.set(SPOTLIGHT, {"EnabledState": (1, winreg.REG_DWORD)})
    code, out = pc.run("background", text=text)
    assert code == 0 and "RESULT: OK" in out, out
    assert f"text: {text or os.environ['COMPUTERNAME'].lower()}" in out
    _check_image(pc.image.read_bytes(), (1280, 720))
    assert pc.get(r"HKCU\Control Panel\Desktop", "WallpaperStyle", "TileWallpaper") == {
        "WallpaperStyle": ("10", winreg.REG_SZ), "TileWallpaper": ("0", winreg.REG_SZ)}
    assert pc.get(r"HKCU\Control Panel\Colors", "Background")["Background"] == ("0 0 0", winreg.REG_SZ)
    assert pc.get(SPOTLIGHT, "EnabledState")["EnabledState"] == (0, winreg.REG_DWORD)
    policy = pc.get(r"HKCU\Software\Policies\Microsoft\Windows\CloudContent", "DisableSpotlightCollectionOnDesktop")
    assert policy["DisableSpotlightCollectionOnDesktop"] == (1, winreg.REG_DWORD)


@pytest.mark.parametrize("size", [(800, 600), (1080, 1920), (3840, 2160)])
def test_the_text_fits_any_screen(pc, size):
    code, out = pc.run("background", f"[ShopPcDesktop]::Size = {size[0]}, {size[1]}\n", "m" * 15)
    assert code == 0, out
    _check_image(pc.image.read_bytes(), size)


def test_the_spotlight_key_is_not_created(pc):
    assert pc.run("background")[0] == 0
    assert not pc.exists(SPOTLIGHT)


def test_the_background_snapshot_holds_the_old_state(pc):
    assert pc.run("background")[0] == 0
    snapshot = pc.snapshot()
    assert snapshot["wallpaper"] == str(pc.picture) and snapshot["desktopColor"] == 255
    entries = {entry["name"]: entry for entry in snapshot["registry"]}
    for name in ("WallpaperStyle", "Background", "BackgroundType", "DisableSpotlightCollectionOnDesktop",
                 "EnabledState"):
        assert entries[name]["exists"] is False


def _sddl(path) -> str:
    return powershell(f"(Get-Acl -LiteralPath {q(path)}).Sddl")


def test_only_administrators_and_system_can_write(pc):
    assert pc.run("background")[0] == 0
    [copy] = (pc.data / SNAPSHOTS).glob("*.img")
    for path, users_read in [(pc.image.parent, True), (pc.image, True), (copy.parent, False), (copy, False)]:
        sddl = _sddl(path)
        assert sddl.startswith(("O:BA", "O:SY")) and "D:P" in sddl, sddl
        others = [ace.rstrip(")") for ace in sddl.split("(")[1:] if not ace.rstrip(")").endswith((";;;BA", ";;;SY"))]
        assert len(others) == int(users_read), sddl
        assert all(ace.endswith(";;;BU") and "0x1200a9" in ace for ace in others), sddl


def _plain(folder, _pc) -> None:
    folder.mkdir()


def _writable(folder, _pc) -> None:
    folder.mkdir()
    powershell(f"""$ErrorActionPreference='Stop'; $a = New-Object Security.AccessControl.DirectorySecurity
$a.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;BU)')
[IO.Directory]::SetAccessControl({q(folder)}, $a)""")


def _pre_owned(folder, _pc) -> None:
    folder.mkdir()
    powershell(f"""$ErrorActionPreference='Stop'; $a = New-Object Security.AccessControl.DirectorySecurity
$a.SetSecurityDescriptorSddlForm('D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)')
[IO.Directory]::SetAccessControl({q(folder)}, $a)""")
    # Good rights, but the owner could give itself any right
    subprocess.run(["icacls", str(folder), "/setowner", "*S-1-5-32-545"], check=True, capture_output=True)


def _junction(folder, pc) -> None:
    target = pc.tmp / f"target of {folder.name}"
    # A target that would pass every check itself
    powershell(f"""$ErrorActionPreference='Stop'; $a = New-Object Security.AccessControl.DirectorySecurity
$a.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)')
[void][IO.Directory]::CreateDirectory({q(target)}, $a)""")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(folder), str(target)], check=True, capture_output=True)


def _dangling(folder, pc) -> None:
    _junction(folder, pc)
    shutil.rmtree(pc.tmp / f"target of {folder.name}")


def _file(folder, _pc) -> None:
    folder.write_text("planted")


@pytest.mark.parametrize("name", [SNAPSHOTS, WALLPAPERS])
@pytest.mark.parametrize("plant", [_plain, _writable, _pre_owned, _junction, _dangling, _file])
def test_a_folder_that_is_not_ours_is_refused_and_left_as_it_is(pc, name, plant):
    folder = pc.data / name
    plant(folder, pc)
    before = _sddl(folder) if folder.exists() else None
    if plant in (_plain, _writable, _pre_owned):
        (folder / "planted.json").write_text("forged")
    code, out = pc.run("background", "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and str(folder) in out and "RAN" not in out, out
    assert not pc.exists(r"HKCU\Control Panel\Colors")
    if before is not None:
        assert _sddl(folder) == before
    if plant in (_plain, _writable, _pre_owned):
        assert [path.name for path in folder.iterdir()] == ["planted.json"]
    if plant is _junction:
        assert list((pc.tmp / f"target of {folder.name}").iterdir()) == []


def test_the_folders_of_the_older_scripts_are_left_alone(pc):
    old = [pc.data / "remoteos-shop-pc", pc.data / "remoteos-shop-background"]
    for folder in old:
        folder.mkdir()
        (folder / "old").write_text("old")
    before = [_sddl(folder) for folder in old]
    code, out = pc.run("background")
    assert code == 0, out
    assert [_sddl(folder) for folder in old] == before
    assert all([path.name for path in folder.iterdir()] == ["old"] for folder in old)


# --- the old picture ------------------------------------------------------------------------------


def _copies(pc, snapshot: dict) -> dict[str, bytes]:
    for image in snapshot["images"]:
        assert os.path.dirname(image["copy"]) == str(pc.data / SNAPSHOTS)
    return {image["source"]: open(image["copy"], "rb").read() for image in snapshot["images"]}


def test_the_old_picture_and_windows_own_copy_are_saved(pc):
    transcoded = pc.themes / "TranscodedWallpaper"
    transcoded.write_bytes(b"windows own copy")
    code, out = pc.run("background")
    assert code == 0, out
    assert _copies(pc, pc.snapshot()) == {str(pc.picture): OLD, str(transcoded): b"windows own copy"}


def test_a_second_run_with_another_text_keeps_the_first_picture(pc):
    assert pc.run("background", text="first")[0] == 0
    first = pc.image
    drawn = first.read_bytes()
    [old_snapshot] = pc.data.rglob("*.json")
    pc.hkcu(first)
    code, out = pc.run("background", f"[ShopPcDesktop]::Path = {q(first)}\n[ShopPcDesktop]::Monitors = {q(first)}\n",
                       "second")
    assert code == 0, out
    assert first.read_bytes() == drawn
    [second] = [path for path in first.parent.glob("*.png") if path != first]
    assert second.read_bytes() != drawn
    [path] = [path for path in pc.data.rglob("*.json") if path != old_snapshot]
    assert _copies(pc, json.loads(path.read_text(encoding="utf-8"))) == {str(first): drawn}


@pytest.mark.parametrize("name", ["TranscodedWallpaper", "Transcoded_000"])
def test_a_leftover_is_no_proof_of_a_picture_that_is_gone(pc, name):
    pc.picture.unlink()
    (pc.themes / name).write_bytes(b"may be any older picture")
    code, out = pc.run("background", "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and "RAN" not in out, out
    _failed(out, "missing")
    assert "cannot be restored" in out and "a solid colour" in out and "run this again" in out
    assert not pc.exists(r"HKCU\Control Panel\Colors") and not _files(pc)


def _files(pc) -> list[str]:
    return sorted(path.name for path in pc.data.rglob("*") if path.is_file())


def test_the_copies_of_a_run_that_stops_are_removed_and_older_files_stay(pc):
    assert pc.run("background")[0] == 0
    before = _files(pc)
    with open(pc.themes / "TranscodedWallpaper", "wb") as big:  # after the first copy: too large
        big.truncate(101 * 1024 * 1024)
    code, out = pc.run("background", f"[ShopPcDesktop]::Monitors = [ShopPcDesktop]::Path = {q(pc.picture)}\n")
    assert code == 1 and "100 MB" in out and "no setting was changed" in out, out
    assert _files(pc) == before and "left behind" not in out


@pytest.mark.parametrize("mode", ["background", "keyboard"])
def test_nothing_is_left_when_the_snapshot_itself_fails(pc, mode):
    code, out = pc.run(mode, "function ConvertTo-Json { throw 'no json' }\n")
    assert code == 1 and "no json" in out and "no setting was changed" in out, out
    assert _files(pc) == [] and "left behind" not in out


def test_a_file_that_cannot_be_removed_is_named(pc):
    code, out = pc.run("background", f"""$global:Held = @()
function ConvertTo-Json {{
    foreach ($f in [IO.Directory]::GetFiles({q(pc.data / SNAPSHOTS)})) {{
        $global:Held += New-Object IO.FileStream($f, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    }}
    throw 'no json' }}
""")
    [left] = (pc.data / SNAPSHOTS).iterdir()
    assert code == 1 and "no setting was changed" in out, out
    assert f"left behind: {left}" in out and out.strip().splitlines()[-1].startswith("RESULT: FAILED (1)")
    assert not list((pc.data / WALLPAPERS).iterdir())


# --- Windows Spotlight ----------------------------------------------------------------------------

CBS = "MicrosoftWindows.Client.CBS_test"


def _iris(pc):
    return pc.local / "Packages" / CBS / "LocalCache" / "Microsoft" / "IrisService" / "1234" / "1234.jpg"


def _assets(pc):
    return pc.windows / "SystemApps" / CBS / "DesktopSpotlight" / "Assets" / "Images" / "image_2.jpg"


def _shows(path) -> str:
    return f"[ShopPcDesktop]::Path = {q(path)}\n[ShopPcDesktop]::Monitors = {q(path)}\n"


def _transcoded(pc):
    return pc.themes / "TranscodedWallpaper"


ANSWERS = [
    "", "[ShopPcDesktop]::Slideshow = 1\n", "[ShopPcDesktop]::Slideshow = 2\n", "[ShopPcDesktop]::Slideshow = 3\n",
    "[ShopPcDesktop]::Slideshow = 7\n", "[ShopPcDesktop]::Monitors = [ShopPcDesktop]::Path, 'C:\\other.jpg'\n",
    "[ShopPcDesktop]::Monitors = [ShopPcDesktop]::Path, ''\n", "[ShopPcDesktop]::Monitors = ''\n",
    "[ShopPcDesktop]::Monitors = @()\n", "[ShopPcDesktop]::Broken = $true\n",
    "[ShopPcDesktop]::MonitorsBroken = $true\n",
    "[ShopPcDesktop]::Broken = $true\n[ShopPcDesktop]::MonitorsBroken = $true\n",
]


def _is_spotlight(pc, path, spi, answer: str) -> dict:
    """HKCU (what was measured) shows *path*, SPI (not measured) shows *spi*. -> the snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"spotlight picture")
    pc.hkcu(path)
    code, out = pc.run("background", _shows(spi) + answer)  # no BackgroundType, as measured on Windows 10
    assert code == 0 and "RESULT: OK" in out and "NOTE: recognised as Windows Spotlight by its folder" in out, out
    assert "may not be restorable" in out and "cannot be restored" in out and "links are not resolved" in out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "spotlight" and snapshot["exactPictureMayNotBeRestorable"] is True
    assert snapshot["wallpaperHkcu"] == str(path) and snapshot["wallpaper"] == str(spi)
    assert snapshot["kinds"].startswith("HKCU: Spotlight folder, SPI: ")
    assert _copies(pc, snapshot)[str(path)] == b"spotlight picture"
    names = {entry["name"]: entry for entry in snapshot["registry"]}
    assert names["Wallpaper"]["value"] == str(path) and names["BackgroundType"]["exists"] is False
    # What the API said is kept: it was not measured with Spotlight on
    assert set(snapshot["desktopApi"]) == {"status", "perScreen"}
    return snapshot


SPI = {
    "the same": lambda pc, path: path,
    "the other Spotlight folder": lambda pc, path: _assets(pc) if path == _iris(pc) else _iris(pc),
    "empty": lambda pc, path: "",
    "TranscodedWallpaper": lambda pc, path: _transcoded(pc),
}


@pytest.mark.parametrize("answer", [ANSWERS[0], ANSWERS[3], ANSWERS[5], ANSWERS[-1]])
@pytest.mark.parametrize("spi", list(SPI))
@pytest.mark.parametrize("where", [_iris, _assets])
def test_spotlight_in_hkcu_is_confirmed_by_each_accepted_spi_result(pc, where, spi, answer):
    _is_spotlight(pc, where(pc), SPI[spi](pc, where(pc)), answer)


@pytest.mark.parametrize("answer", ANSWERS)
def test_confirmed_spotlight_is_replaced_whatever_the_wallpaper_api_answers(pc, answer):
    _transcoded(pc).write_bytes(b"windows own copy")
    snapshot = _is_spotlight(pc, _iris(pc), _transcoded(pc), answer)
    assert _copies(pc, snapshot)[str(_transcoded(pc))] == b"windows own copy"


def _upper(path) -> str:
    return str(path).upper()


def _short(path) -> str:
    buffer = ctypes.create_unicode_buffer(1024)
    assert ctypes.WinDLL("kernel32").GetShortPathNameW(str(path), buffer, 1024)
    assert "~" in buffer.value  # the runner's drive has 8.3 names (its TEMP is one)
    return buffer.value


@pytest.mark.parametrize("spelling", [_upper, _short])
@pytest.mark.parametrize("where", [_iris, _assets, _transcoded])
def test_another_spelling_of_the_same_path_is_the_same(pc, where, spelling):
    for path in (_iris(pc), where(pc)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"spotlight picture")
    pc.hkcu(_iris(pc) if where is _transcoded else spelling(where(pc)))
    code, out = pc.run("background", _shows(spelling(where(pc))) + "[ShopPcDesktop]::Slideshow = 2\n")
    assert code == 0 and pc.snapshot()["mode"] == "spotlight", out


@pytest.mark.parametrize("where", [_iris, _assets])
def test_confirmed_spotlight_needs_no_picture_file_and_keeps_its_old_values(pc, where):
    pc.set(SPOTLIGHT, {"EnabledState": (1, winreg.REG_DWORD)})
    pc.hkcu(where(pc))
    code, out = pc.run("background", _shows(where(pc)) + "[ShopPcDesktop]::Slideshow = 2\n")
    assert code == 0 and "1 old picture(s) could not be copied" in out, out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "spotlight" and snapshot["images"] == []
    assert snapshot["notCopied"] == [{"source": str(where(pc)), "reason": "missing"}]
    [enabled] = [entry for entry in snapshot["registry"] if entry["name"] == "EnabledState"]
    assert enabled["value"] == 1
    assert pc.get(SPOTLIGHT, "EnabledState")["EnabledState"] == (0, winreg.REG_DWORD)


def test_a_spotlight_picture_that_is_too_large_is_reported(pc):
    path = _iris(pc)
    path.parent.mkdir(parents=True)
    with open(path, "wb") as big:
        big.truncate(101 * 1024 * 1024)
    pc.hkcu(path)
    code, out = pc.run("background", _shows(path))
    assert code == 0 and "1 old picture(s) could not be copied" in out, out
    snapshot = pc.snapshot()
    assert snapshot["images"] == [] and snapshot["notCopied"][0]["reason"] == "larger than 100 MB"


STRICT = [  # HKCU, SPI, and the kinds that the refusal names
    (_iris, lambda pc: pc.picture, "HKCU: Spotlight folder, SPI: ordinary picture"),
    (_assets, lambda pc: pc.picture, "HKCU: Spotlight folder, SPI: ordinary picture"),
    (_iris, lambda pc: pc.tmp / "TranscodedWallpaper", "HKCU: Spotlight folder, SPI: ordinary picture"),
    (_iris, lambda pc: pc.themes / "Transcoded_000", "HKCU: Spotlight folder, SPI: ordinary picture"),
    (None, _iris, "HKCU: empty, SPI: Spotlight folder"),
    (_transcoded, _assets, "HKCU: TranscodedWallpaper, SPI: Spotlight folder"),
    (lambda pc: pc.picture, _iris, "HKCU: ordinary picture, SPI: Spotlight folder"),
    (None, lambda pc: pc.picture, "HKCU: empty, SPI: ordinary picture"),
    (lambda pc: pc.picture, _transcoded, "HKCU: ordinary picture, SPI: TranscodedWallpaper"),
    (None, lambda pc: "", "HKCU: empty, SPI: empty"),
]


@pytest.mark.parametrize("answer", [ANSWERS[2], ANSWERS[5], ANSWERS[9], ANSWERS[10]])
@pytest.mark.parametrize("case", range(len(STRICT)))
def test_everything_else_is_checked_strictly_and_the_refusal_names_the_kinds_only(pc, case, answer):
    hkcu, spi, kinds = STRICT[case]
    pc.hkcu(hkcu(pc) if hkcu else "")
    pc.set(SPOTLIGHT, {"EnabledState": (1, winreg.REG_DWORD)})  # never counts
    code, out = pc.run("background", _shows(spi(pc)) + answer +
                       "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and kinds in out and "cause is unknown" in out and "RAN" not in out, out
    assert "no setting was changed" in out and not pc.exists(r"HKCU\Control Panel\Colors") and not _files(pc)
    for path in (spi(pc), hkcu(pc) if hkcu else ""):
        assert not str(path) or str(path) not in out


def test_an_ordinary_picture_with_a_spotlight_value_in_hkcu_keeps_both(pc):
    path = _iris(pc)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"spotlight picture")
    pc.hkcu(path)
    code, out = pc.run("background")
    assert code == 0 and "NOTE: the two sources disagree" in out and str(path) not in out, out
    assert "HKCU: Spotlight folder, SPI: ordinary picture" in out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "uncertain" and snapshot["exactPictureMayNotBeRestorable"] is True
    assert (snapshot["wallpaperHkcu"], snapshot["wallpaper"]) == (str(path), str(pc.picture))
    assert _copies(pc, snapshot) == {str(pc.picture): OLD, str(path): b"spotlight picture"}


@pytest.mark.parametrize(("hkcu", "spi", "kinds"), [
    ("", "picture", "HKCU: empty, SPI: ordinary picture"),
    ("picture", "", "HKCU: ordinary picture, SPI: empty"),
    ("other", "picture", "HKCU: ordinary picture, SPI: ordinary picture"),
    ("picture", "transcoded", "HKCU: ordinary picture, SPI: TranscodedWallpaper"),
])
def test_two_sources_that_disagree_are_saved_as_uncertain(pc, hkcu, spi, kinds):
    paths = {"": "", "picture": pc.picture, "other": pc.tmp / "other.jpg", "transcoded": _transcoded(pc)}
    for name in ("other", "transcoded"):
        if name in (hkcu, spi):
            paths[name].write_bytes(b"another picture")
    pc.hkcu(paths[hkcu])
    code, out = pc.run("background", _shows(paths[spi]))
    assert code == 0 and "RESULT: OK" in out and f"NOTE: the two sources disagree ({kinds})" in out, out
    assert "uncertain" in out and "may not be restorable" in out and str(pc.picture) not in out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "uncertain" and snapshot["exactPictureMayNotBeRestorable"] is True
    assert set(_copies(pc, snapshot)) == {str(paths[name]) for name in (hkcu, spi) if name}


@pytest.mark.parametrize("spelling", [str, lambda path: str(path).upper(), lambda path: _short(path)])
def test_two_spellings_of_one_picture_agree(pc, spelling):
    pc.hkcu(spelling(pc.picture))
    code, out = pc.run("background")
    assert code == 0 and "NOTE" not in out and "WARNING" not in out, out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "picture" and snapshot["exactPictureMayNotBeRestorable"] is False


def test_a_picture_missing_only_in_hkcu_is_a_warning_and_may_not_be_restorable(pc):
    missing = pc.tmp / "gone.jpg"
    pc.hkcu(missing)
    code, out = pc.run("background")
    assert code == 0 and "NOTE: the two sources disagree" in out, out
    assert "WARNING: 1 old picture(s) could not be copied: missing" in out and str(missing) not in out
    snapshot = pc.snapshot()
    assert snapshot["mode"] == "uncertain" and snapshot["exactPictureMayNotBeRestorable"] is True
    assert snapshot["notCopied"] == [{"source": str(missing), "reason": "missing"}]


@pytest.mark.parametrize("where", ["SPI", "the API"])
def test_a_missing_picture_from_spi_or_the_api_stops_the_run(pc, where):
    missing = q(pc.tmp / "gone.jpg")
    breaks = f"[ShopPcDesktop]::{'Path' if where == 'SPI' else 'Monitors'} = {missing}\n"
    code, out = pc.run("background", breaks + "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "the old picture is missing" in out and "no setting was changed" in out, out
    assert "RAN" not in out and not _files(pc)


def test_a_picture_that_cannot_be_read_is_refused_without_its_path(pc):
    pc.hkcu(pc.picture)
    code, out = pc.run("background", f"""$global:Held = New-Object IO.FileStream({q(pc.picture)},
    [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
""")
    assert code == 1 and "could not be read" in out and "no setting was changed" in out, out
    assert str(pc.picture) not in out and not _files(pc)


LOOKALIKES = [
    "{tmp}\\IrisService\\1\\1.jpg", "{tmp}\\DesktopSpotlight\\Assets\\Images\\image_2.jpg",
    "{tmp}\\Packages\\{cbs}\\LocalCache\\Microsoft\\IrisService\\1\\1.jpg",
    "{local}\\Packages\\Other.{cbs}\\LocalCache\\Microsoft\\IrisService\\1\\1.jpg",
    "{local}\\Packages\\MicrosoftWindows.Client.CBSX_test\\LocalCache\\Microsoft\\IrisService\\1\\1.jpg",
    "{local}\\Packages\\x\\{cbs}\\LocalCache\\Microsoft\\IrisService\\1\\1.jpg",
    "{local}\\Packages\\{cbs}\\LocalCache\\Microsoft\\IrisServiceX\\1\\1.jpg",
    "{local}\\Packages\\{cbs}\\LocalCache\\Microsoft\\IrisService",
    "{local}\\Packages\\{cbs}\\LocalCache\\Microsoft\\IrisService\\..\\..\\mine.jpg",
    "{local}X\\Packages\\{cbs}\\LocalCache\\Microsoft\\IrisService\\1\\1.jpg",
    "{local}\\SystemApps\\{cbs}\\DesktopSpotlight\\Assets\\Images\\image_2.jpg",
    "{windows}\\SystemApps\\{cbs}\\Other\\Assets\\Images\\image_2.jpg",
    "{windows}\\SystemApps\\{cbs}\\DesktopSpotlight\\Assets\\Images\\..\\..\\..\\mine.jpg",
    "{windows}\\Web\\DesktopSpotlight\\Assets\\Images\\image_2.jpg",
]


@pytest.mark.parametrize("lookalike", LOOKALIKES)
def test_a_path_that_only_looks_like_spotlight_is_checked_strictly(pc, lookalike):
    path = lookalike.format(tmp=pc.tmp, local=pc.local, windows=pc.windows, cbs=CBS)
    # Even with every registry sign of Spotlight
    pc.set(SPOTLIGHT, {"EnabledState": (1, winreg.REG_DWORD)})
    wallpapers = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Wallpapers"
    pc.set(wallpapers, {"BackgroundType": (3, winreg.REG_DWORD)})
    pc.hkcu(path)
    code, out = pc.run("background", _shows(path) + "[ShopPcDesktop]::Slideshow = 2\n"
                       "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and "RAN" not in out, out
    assert pc.get(SPOTLIGHT, "EnabledState")["EnabledState"] == (1, winreg.REG_DWORD)
    assert not _files(pc)


def test_a_slideshow_with_a_leftover_spotlight_value_is_refused(pc):
    pc.set(SPOTLIGHT, {"EnabledState": (1, winreg.REG_DWORD)})
    code, out = pc.run("background", "[ShopPcDesktop]::Slideshow = 3\n")
    assert code == 1 and "cause is unknown" in out and "no setting was changed" in out, out
    assert not pc.exists(r"HKCU\Control Panel\Colors")


def test_the_spotlight_folders_are_below_the_real_windows_folders():
    out = powershell("\"$([Environment]::GetFolderPath('LocalApplicationData'))|"
                     "$([Environment]::GetFolderPath('Windows'))|$([Environment]::GetFolderPath('ApplicationData'))\"")
    assert out.lower() == "|".join(os.environ[n] for n in ("LOCALAPPDATA", "SystemRoot", "APPDATA")).lower()


def test_no_picture_at_all_needs_no_copy(pc):
    pc.hkcu("")
    code, out = pc.run("background", "[ShopPcDesktop]::Path = ''\n[ShopPcDesktop]::Monitors = ''\n")
    assert code == 0 and pc.snapshot()["images"] == [] and "NOTE" not in out, out
    assert pc.snapshot()["mode"] == "none" and pc.snapshot()["exactPictureMayNotBeRestorable"] is False


@pytest.mark.parametrize(("breaks", "says"), [
    ("[IO.File]::Delete([ShopPcDesktop]::Path)\n", "missing"),
    ("[ShopPcDesktop]::Slideshow = 2\n", "status 2"),
    ("[ShopPcDesktop]::Slideshow = 3\n", "status 3"),
    ("[ShopPcDesktop]::Monitors = [ShopPcDesktop]::Path, 'C:\\other.jpg'\n", "screens"),
    ("[ShopPcDesktop]::Monitors = [ShopPcDesktop]::Path, ''\n", "screens"),
    ("[ShopPcDesktop]::Broken = $true\n", "no shell"),
    ("[ShopPcDesktop]::MonitorsBroken = $true\n", "no monitors"),
])
def test_nothing_changes_when_the_old_background_cannot_be_saved(pc, breaks, says):
    code, out = pc.run("background", breaks + "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "no setting was changed" in out and says in out and "RAN" not in out, out
    # Another Windows build can show Spotlight in a way that is not recognised: never a claim about the cause
    assert "cause is unknown" in out and "is a slideshow" not in out and not _files(pc)
    assert not pc.exists(r"HKCU\Control Panel\Colors")


# --- as the Shell tool sends it -------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "breaks", "code", "last"), [
    ("keyboard", "", 0, "RESULT: OK, 8 settings read back"),
    ("keyboard", "function Set-WinDefaultInputMethodOverride { }\n", 1, "RESULT: FAILED (1): default input"),
    ("background", "", 0, "RESULT: OK, "),
    ("background", "function Start-Process { }\n", 1, "RESULT: FAILED (1): explorer"),
])
def test_each_mode_works_as_the_text_of_a_shell_call(pc, mode, breaks, code, last):
    got, out = pc.run(mode, breaks, as_text=True)
    assert got == code and out.strip().splitlines()[-1].startswith(last), out


@pytest.mark.parametrize(("breaks", "says"), [
    ("[ShopPcDesktop]::Ignore = $true\n", "wallpaper"),
    ("[ShopPcDesktop]::Ignore = $true\n", "desktop color"),
    ("function New-ItemProperty { }\n", "WallpaperStyle"),
    ("function Start-Process { }\n", "explorer"),
])
def test_a_background_setting_that_did_not_stick_is_a_failure(pc, breaks, says):
    code, out = pc.run("background", breaks)
    assert code == 1, out
    _failed(out, says)


@pytest.mark.parametrize("mode", ["keyboard", "background"])
def test_nothing_changes_when_the_snapshot_cannot_be_saved(pc, mode):
    blocked = pc.tmp / "a-file"
    blocked.write_text("x")
    code, out = pc.run(mode, "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n", data=str(blocked))
    assert code == 1 and "no setting was changed" in out and "RAN" not in out, out
    assert not pc.exists(TOGGLE) and not pc.exists(r"HKCU\Control Panel\Colors")


@pytest.mark.parametrize(("name", "mode", "text"), [
    ("background.ps1", "", ""), ("keyboard.ps1", "", ""), ("background.ps1", "both", ""),
    ("keyboard.ps1", "background", ""), ("background.ps1", "keyboard", ""), ("keyboard.ps1", "keyboard", "x"),
    ("background.ps1", "background", "a b"),
])
def test_a_wrong_choice_changes_nothing(pc, name, mode, text):
    code, out = pc.run(mode, "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n", text, name=name)
    assert code == 1 and "no setting was changed" in out and "RAN" not in out
    assert not list(pc.data.iterdir())


# --- what the fakes stand for ---------------------------------------------------------------------


def test_the_real_native_class():
    source = native_class(settings_script("background.ps1", "background"), "ShopPcDesktop")
    width, height, color = powershell(
        f"$ErrorActionPreference='Stop'\n{source}\n$s = [ShopPcDesktop]::ScreenSize()\n"
        "$p = [ShopPcDesktop]::Wallpaper(); if ($null -eq $p) { throw 'no path' }\n"
        "\"$($s[0]) $($s[1]) $([ShopPcDesktop]::DesktopColor())\"").split()
    assert int(width) >= 640 and int(height) >= 480 and int(color) >= 0


def test_the_real_desktop_wallpaper_api():
    """IDesktopWallpaper, read only: a wrong method order would answer nonsense here."""
    source = native_class(settings_script("background.ps1", "background"), "ShopPcDesktop")
    status, count, same = powershell(
        f"$ErrorActionPreference='Stop'\n{source}\n$w = [ShopPcDesktop]::MonitorWallpapers()\n"
        "$odd = @($w | Where-Object { $_ -and $_ -notmatch '^([A-Za-z]:|\\\\)' }).Count\n"
        "\"$([ShopPcDesktop]::SlideshowStatus()) $($w.Count) $odd\"").split()
    assert 0 <= int(status) <= 7 and int(count) >= 1 and same == "0"


def test_the_real_language_cmdlets_have_the_shape_the_script_uses():
    """The override is set, read by the property the script reads, and put back. The language list is only
    read and built: never set on the runner."""
    out = powershell(f"""$ErrorActionPreference='Stop'
$before = (Get-WinDefaultInputMethodOverride).InputMethodTip
try {{
    Set-WinDefaultInputMethodOverride -InputTip '{SK}'
    $set = (Get-WinDefaultInputMethodOverride).InputMethodTip
}} finally {{
    if ($before) {{ Set-WinDefaultInputMethodOverride -InputTip $before }} else {{ Set-WinDefaultInputMethodOverride }}
}}
$after = (Get-WinDefaultInputMethodOverride).InputMethodTip
$list = New-WinUserLanguageList -Language 'sk'
$one = $list[0]; $list.Clear()
[void]$one.InputMethodTips.Remove('{SK}'); $one.InputMethodTips.Insert(0, '{SK}'); $list.Add($one)
$tags = @(foreach ($l in (Get-WinUserLanguageList)) {{ $l.LanguageTag }})
"$set|$($after -eq $before)|$($list.Count)|$($list[0].InputMethodTips[0])|$($tags.Count -gt 0)"
""")
    assert out == f"{SK}|True|1|{SK}|True"

