"""Run the shop PC skill's PowerShell scripts in real Windows PowerShell 5.1 (#141).

A failing step is a PowerShell function with the cmdlet's name (functions win over cmdlets), or a
fake of the script's own native class defined before it runs: the scripts have no test hooks.
"""

from __future__ import annotations

import base64
import ctypes
import re
import secrets
import subprocess
import winreg
from ctypes import wintypes
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "slovnormal-shop-pc"
WINLOGON = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
BOOT = ("$l=[Console]::In.ReadLine(); & ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString("
        "[Convert]::FromBase64String($l))))")


def settings_script(name: str, mode: str, text: str = "") -> str:
    """The text run-settings.sh sends: the choice, the library, the script."""
    parts = [(SKILL / part).read_text(encoding="utf-8") for part in ("settings-lib.ps1", name)]
    return f"$ShopMode = '{mode}'; $ShopText = '{text}'\n" + "".join(parts)


def redirect(script: str, root: str) -> str:
    """Every registry path below *root* (a key of the test's own)."""
    hives = {"HKLM:": "HKLM", "HKCU:": "HKCU", "Registry::HKEY_USERS": "HKU"}
    # One pass: the new paths start with HKCU:\\ themselves
    return re.sub(r"(HKLM:|HKCU:|Registry::HKEY_USERS)\\", lambda match: f"{root}\\{hives[match[1]]}\\", script)


def q(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def core(password: str) -> str:
    """The random ASCII end of a test password: the output's code page cannot change it (cp437 has no ž)."""
    return password[-16:]


def new_password() -> str:
    return "Aa1!ž" + secrets.token_hex(8)


def run_piped(script: str, lines: list[str], tmp_path: Path | None = None, prelude: str = "") -> tuple[int, str, str]:
    """Start *script* as set-autologon.sh does: the bootstrap reads it from stdin line 1."""
    if prelude:
        assert tmp_path is not None
        path = tmp_path / "boot.ps1"
        path.write_text(prelude + "\n" + BOOT + "\n", encoding="utf-8-sig")
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    else:
        argv = ["powershell", "-NoProfile", "-EncodedCommand", base64.b64encode(BOOT.encode("utf-16-le")).decode()]
    stdin = "".join(line + "\n" for line in [b64(script), *lines])
    result = subprocess.run(argv, input=stdin.encode(), capture_output=True, timeout=180)
    return result.returncode, result.stdout.decode("oem", "replace"), result.stderr.decode("oem", "replace")


def powershell(body: str, **env: str) -> str:
    import os

    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", body], capture_output=True,
                            text=True, encoding="oem", timeout=120, stdin=subprocess.DEVNULL,
                            env={**os.environ, **env})
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def read_values(root: int, key: str, names: tuple[str, ...]) -> dict[str, tuple[object, int] | None]:
    """Each value with its type, None when it is absent."""
    found: dict[str, tuple[object, int] | None] = {}
    with winreg.OpenKey(root, key) as handle:
        for name in names:
            try:
                found[name] = winreg.QueryValueEx(handle, name)
            except FileNotFoundError:
                found[name] = None
    return found


def write_values(root: int, key: str, values: dict[str, tuple[object, int] | None]) -> None:
    with winreg.OpenKey(root, key, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as handle:
        for name, value in values.items():
            if value is not None:
                winreg.SetValueEx(handle, name, 0, value[1], value[0])
                continue
            try:
                winreg.DeleteValue(handle, name)
            except FileNotFoundError:
                continue


class _LsaString(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", ctypes.c_void_p), ("ObjectName", ctypes.c_void_p),
                ("Attributes", wintypes.ULONG), ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p)]


class LsaSecret:
    """The machine's LSA secret DefaultPassword, as raw bytes (None = absent)."""

    KEY = "DefaultPassword"
    NOT_FOUND = 0xC0000034

    def __init__(self) -> None:
        self.api = ctypes.WinDLL("advapi32")
        for name in ("LsaOpenPolicy", "LsaStorePrivateData", "LsaRetrievePrivateData"):
            getattr(self.api, name).restype = wintypes.ULONG
        self.api.LsaClose.argtypes = [ctypes.c_void_p]
        self.api.LsaFreeMemory.argtypes = [ctypes.c_void_p]

    def _open(self, access: int) -> ctypes.c_void_p:
        attributes, policy = _ObjectAttributes(Length=ctypes.sizeof(_ObjectAttributes)), ctypes.c_void_p()
        status = self.api.LsaOpenPolicy(None, ctypes.byref(attributes), access, ctypes.byref(policy))
        assert status == 0, hex(status)
        return policy

    @staticmethod
    def _string(raw: bytes) -> tuple[_LsaString, object]:
        buffer = ctypes.create_string_buffer(raw, len(raw) + 2)
        return _LsaString(len(raw), len(raw) + 2, ctypes.cast(buffer, ctypes.c_void_p)), buffer

    def read(self) -> bytes | None:
        policy, data = self._open(0x4), ctypes.POINTER(_LsaString)()
        try:
            key, _keep = self._string(self.KEY.encode("utf-16-le"))
            status = self.api.LsaRetrievePrivateData(policy, ctypes.byref(key), ctypes.byref(data))
            if status == self.NOT_FOUND:
                return None
            assert status == 0, hex(status)
            if not data:
                return b""
            value = ctypes.string_at(data.contents.Buffer, data.contents.Length) if data.contents.Length else b""
            self.api.LsaFreeMemory(ctypes.cast(data, ctypes.c_void_p))
            return value
        finally:
            self.api.LsaClose(policy)

    def write(self, value: bytes | None) -> None:
        policy = self._open(0x20)
        try:
            key, _keep_key = self._string(self.KEY.encode("utf-16-le"))
            if value is None:
                status = self.api.LsaStorePrivateData(policy, ctypes.byref(key), None)
                assert status in (0, self.NOT_FOUND), hex(status)
                return
            data, _keep_data = self._string(value)
            status = self.api.LsaStorePrivateData(policy, ctypes.byref(key), ctypes.byref(data))
            assert status == 0, hex(status)
        finally:
            self.api.LsaClose(policy)


class Account:
    """A disposable local administrator. The caller removes it."""

    def __init__(self) -> None:
        self.name = "rmtest" + secrets.token_hex(4)
        self.password = new_password()
        self._create()

    def _create(self) -> None:
        powershell(
            "$ErrorActionPreference='Stop'; $s = New-Object Security.SecureString; "
            "foreach ($c in [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:PW_B64)).ToCharArray())"
            " { $s.AppendChar($c) }; "
            f"New-LocalUser -Name {self.name} -Password $s -PasswordNeverExpires | Out-Null; "
            f"try {{ Add-LocalGroupMember -SID S-1-5-32-544 -Member {self.name} }} "
            f"catch {{ Remove-LocalUser -Name {self.name}; throw }}", PW_B64=b64(self.password))

    def lock_flag(self) -> None:
        # Windows refuses to set it on an administrator ("Cannot remove the last Administrator", even with another
        # enabled one), so it is set before the account becomes one, as on a PC where it is found set
        group = f"-SID S-1-5-32-544 -Member {self.name}"
        powershell(f"$ErrorActionPreference='Stop'; Remove-LocalGroupMember {group}; "
                   f"Set-LocalUser {self.name} -UserMayChangePassword $false; Add-LocalGroupMember {group}")

    def may_change(self) -> bool:
        return powershell(f"(Get-LocalUser {self.name}).UserMayChangePassword") == "True"

    def accepts(self, password: str) -> bool:
        token = wintypes.HANDLE()
        logon = ctypes.WinDLL("advapi32", use_last_error=True).LogonUserW
        ok = logon(self.name, ".", password, 2, 0, ctypes.byref(token))
        if ok:
            ctypes.WinDLL("kernel32").CloseHandle(token)
        return bool(ok)

    def remove(self) -> None:
        powershell(f"$ErrorActionPreference='Stop'; Remove-LocalUser -Name {self.name}")
