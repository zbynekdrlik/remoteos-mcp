"""The shop PC skill's desktop.ps1 (#141) in Windows PowerShell 5.1: the keyboard, and the black
background with the shop code.

The registry is below a key of the test's own; the language cmdlets, the native calls and explorer are
fakes. Real: the drawing, the protected folder, and two tests of what the fakes stand for.
"""

from __future__ import annotations

import io
import json
import os
import secrets
import subprocess
import winreg

import pytest
from PIL import Image
from shop_pc_harness import powershell, q, read_values, redirect, settings_script, write_values

SK, EN = "041B:0000041B", "0409:00000409"

FAKES = r"""
Add-Type -TypeDefinition @'
using System;
public static class ShopPcDesktop {
  public static string Path = "C:\\old.jpg"; public static int Color = 255; public static bool Ignore = false;
  public static int[] Size = new int[] { 1280, 720 };
  public static int[] ScreenSize() { return Size; }
  public static string Wallpaper() { return Path; }
  public static void SetWallpaper(string p) { if (!Ignore) Path = p; }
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
SPOTLIGHT = r"HKCU\Software\Microsoft\Windows\CurrentVersion\DesktopSpotlight\Settings"


class Pc:
    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.key = r"Software\remoteos-test-" + secrets.token_hex(6)
        self.root = "HKCU:\\" + self.key
        self.data = tmp_path / "ProgramData"
        self.data.mkdir()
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

    def run(self, mode: str, breaks: str = "", text: str = "", data: str | None = None) -> tuple[int, str]:
        script = redirect(settings_script("desktop.ps1", mode, text), self.root)
        path = self.tmp / "run.ps1"
        path.write_text(FAKES.replace("ROOT", self.root) + breaks + "\n" + script, encoding="utf-8-sig")
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)], capture_output=True,
            text=True, encoding="oem", timeout=180, stdin=subprocess.DEVNULL,
            env={**os.environ, "ProgramData": data or str(self.data)})
        return result.returncode, result.stdout + result.stderr

    def snapshot(self) -> dict:
        [path] = self.data.rglob("*.json")
        return json.loads(path.read_text(encoding="utf-8"))

    @property
    def image(self):
        return self.data / "remoteos-shop-background" / "background.png"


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
    entries = {(entry["path"].split("\\")[-1], entry["name"]): entry for entry in snapshot["registry"]}
    assert entries[("Toggle", "Hotkey")]["exists"] is False
    assert entries[("Preload", "1")]["value"] in ("00000409", "0000041b")


@pytest.mark.parametrize("first", ["en-US", "de-DE"])
def test_another_first_language_is_refused_because_moving_it_could_change_the_display_language(pc, first):
    code, out = pc.run("keyboard", f"$global:Langs.Insert(0, (Lang '{first}' @('0409:00000409')))\n" + SHOW +
                       "function Set-WinUserLanguageList { [Console]::Out.WriteLine('RAN') }\n")
    assert code == 1 and "nothing was changed" in out and "display language" in out and "RAN" not in out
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
    assert snapshot["wallpaper"] == "C:\\old.jpg" and snapshot["desktopColor"] == 255
    entries = {entry["name"]: entry for entry in snapshot["registry"]}
    for name in ("WallpaperStyle", "Background", "BackgroundType", "DisableSpotlightCollectionOnDesktop",
                 "EnabledState"):
        assert entries[name]["exists"] is False


def test_only_administrators_and_system_can_write_the_image(pc):
    folder = pc.image.parent
    folder.mkdir()
    pc.image.write_bytes(b"planted by someone else")
    code, out = pc.run("background")
    assert code == 0, out
    _check_image(pc.image.read_bytes(), (1280, 720))
    for path in (folder, pc.image):
        sddl = powershell(f"(Get-Acl -LiteralPath {q(path)}).Sddl")
        owner, _, rest = sddl.partition("G:")
        assert owner in ("O:BA", "O:SY"), sddl
        writers = [ace for ace in rest.split("(")[1:] if not ace.rstrip(")").endswith((";;;BA", ";;;SY"))]
        assert writers and all(ace.rstrip(")").endswith(";;;BU") and "0x1200a9" in ace for ace in writers), sddl


def test_a_planted_link_is_never_written_through(pc):
    target = pc.tmp / "target"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(pc.image.parent), str(target)], check=True, capture_output=True)
    code, out = pc.run("background")
    assert code == 1 and list(target.iterdir()) == [], out
    _failed(out, "link")


@pytest.mark.parametrize(("breaks", "says"), [
    ("[ShopPcDesktop]::Ignore = $true\n", "wallpaper"),
    ("[ShopPcDesktop]::Ignore = $true\n", "desktop color"),
    ("function New-ItemProperty { }\n", "WallpaperStyle"),
    ("function Set-Acl { throw 'denied' }\n", "image"),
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
    assert code == 1 and "nothing was changed" in out and "RAN" not in out, out
    assert not pc.exists(TOGGLE) and not pc.exists(r"HKCU\Control Panel")


@pytest.mark.parametrize(("mode", "text"), [("", ""), ("both", ""), ("keyboard", "x"), ("background", "a b")])
def test_a_wrong_choice_changes_nothing(pc, mode, text):
    code, out = pc.run(mode, "function Stop-Process { [Console]::Out.WriteLine('RAN') }\n", text)
    assert code == 1 and "nothing was changed" in out and "RAN" not in out
    assert not list(pc.data.iterdir())


# --- what the fakes stand for ---------------------------------------------------------------------


def test_the_real_native_class():
    script = settings_script("desktop.ps1", "keyboard")
    start = script.index("Add-Type -TypeDefinition @'")
    source = script[start:script.index("\n'@", start) + 3]
    width, height, color = powershell(
        f"$ErrorActionPreference='Stop'\n{source}\n$s = [ShopPcDesktop]::ScreenSize()\n"
        "$p = [ShopPcDesktop]::Wallpaper(); if ($null -eq $p) { throw 'no path' }\n"
        "\"$($s[0]) $($s[1]) $([ShopPcDesktop]::DesktopColor())\"").split()
    assert int(width) >= 640 and int(height) >= 480 and int(color) >= 0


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

