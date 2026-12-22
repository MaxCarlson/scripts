"""Native Windows backend. No ability to retrieve an autologon password."""

import ctypes
from ctypes import wintypes
import sys
from typing import Optional

from .autologin import AutoLoginStatus, ConfigurationError

WINLOGON = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
POLICY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"


class LsaString(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p)]


class LsaObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                ("ObjectName", ctypes.POINTER(LsaString)), ("Attributes", wintypes.ULONG),
                ("SecurityDescriptor", ctypes.c_void_p), ("SecurityQualityOfService", ctypes.c_void_p)]


def _lsa_string(value: str):
    data = value.encode("utf-16-le")
    size = len(data) + 2
    if size > 65535:
        raise ConfigurationError("Credential exceeds the LSA string length limit")
    buffer = ctypes.create_string_buffer(data, size)
    return LsaString(len(data), size, ctypes.addressof(buffer)), buffer


class WindowsBackend:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ConfigurationError("Run this command with native Windows Python, not WSL/Linux")
        import winreg

        self.reg = winreg
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)

    def _open(self, path: str = WINLOGON, write: bool = False):
        access = self.reg.KEY_READ | self.reg.KEY_WOW64_64KEY
        if write:
            access |= self.reg.KEY_SET_VALUE
        return self.reg.OpenKey(self.reg.HKEY_LOCAL_MACHINE, path, 0, access)

    def _read(self, key, name: str) -> Optional[str]:
        if name == "DefaultPassword":
            raise ConfigurationError("Reading the password registry value is prohibited")
        try:
            value, kind = self.reg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None
        return value if kind == self.reg.REG_SZ and isinstance(value, str) else "<unexpected registry type>"

    def _present(self, key, name: str) -> bool:
        # NULL data pointer: query only existence, never copy the plaintext password.
        query = self.advapi.RegQueryValueExW
        query.argtypes = [wintypes.HKEY, wintypes.LPCWSTR, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.LONG
        size = wintypes.DWORD()
        result = query(int(key), name, None, None, None, ctypes.byref(size))
        if result == 2:  # ERROR_FILE_NOT_FOUND
            return False
        if result:
            raise ctypes.WinError(result)
        return True

    def status(self) -> AutoLoginStatus:
        with self._open() as key:
            auto = self._read(key, "AutoAdminLogon")
            username = self._read(key, "DefaultUserName")
            domain = self._read(key, "DefaultDomainName")
            plaintext = self._present(key, "DefaultPassword")
            count = self._present(key, "AutoLogonCount")
            force = self._read(key, "ForceAutoLogon")
            banner = bool(self._read(key, "LegalNoticeCaption") or self._read(key, "LegalNoticeText"))
        try:
            with self._open(POLICY) as key:
                banner = banner or bool(self._read(key, "LegalNoticeCaption") or self._read(key, "LegalNoticeText"))
        except FileNotFoundError:
            pass
        enabled = True if auto == "1" else False if auto in (None, "0") else None
        return AutoLoginStatus(enabled, username, domain, plaintext, count, force, banner)

    def computer_name(self) -> str:
        get_name = self.kernel.GetComputerNameW
        get_name.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        get_name.restype = wintypes.BOOL
        buffer = ctypes.create_unicode_buffer(256)
        size = wintypes.DWORD(len(buffer))
        if not get_name(buffer, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value

    def require_admin(self) -> None:
        is_admin = self.shell.IsUserAnAdmin
        is_admin.argtypes = []
        is_admin.restype = wintypes.BOOL
        if not is_admin():
            raise ConfigurationError("Run from an elevated PowerShell or Windows Terminal (as administrator)")

    def validate_credentials(self, username: str, domain: str, password: str) -> None:
        # Local account database only. One interactive validation attempt, never pass credentials to a process.
        logon = self.advapi.LogonUserW
        logon.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                          wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        logon.restype = wintypes.BOOL
        close = self.kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        token = wintypes.HANDLE()
        if not logon(username, ".", password, 2, 0, ctypes.byref(token)):
            code = ctypes.get_last_error()
            raise ConfigurationError(f"Local interactive credential validation failed (Win32 {code}); no changes")
        if not close(token):
            raise ctypes.WinError(ctypes.get_last_error())

    def set_value(self, name: str, value: Optional[str]) -> None:
        if name not in {"AutoAdminLogon", "DefaultUserName", "DefaultDomainName", "DefaultPassword"}:
            raise ConfigurationError("Unsupported Winlogon registry value")
        if name == "DefaultPassword" and value is not None:
            raise ConfigurationError("Refusing to store a plaintext password")
        with self._open(write=True) as key:
            if value is None:
                try:
                    self.reg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
            else:
                self.reg.SetValueEx(key, name, 0, self.reg.REG_SZ, value)
            self.reg.FlushKey(key)

    def store_password(self, password: Optional[str]) -> None:
        # The exact LSA secret name and access mask follow Microsoft's Winlogon example.
        open_policy = self.advapi.LsaOpenPolicy
        open_policy.argtypes = [ctypes.POINTER(LsaString), ctypes.POINTER(LsaObjectAttributes),
                                wintypes.ULONG, ctypes.POINTER(wintypes.HANDLE)]
        open_policy.restype = wintypes.LONG
        store = self.advapi.LsaStorePrivateData
        store.argtypes = [wintypes.HANDLE, ctypes.POINTER(LsaString), ctypes.POINTER(LsaString)]
        store.restype = wintypes.LONG
        close = self.advapi.LsaClose
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.LONG
        convert = self.advapi.LsaNtStatusToWinError
        convert.argtypes = [wintypes.LONG]
        convert.restype = wintypes.ULONG
        key, key_buffer = _lsa_string("DefaultPassword")
        secret, secret_buffer = _lsa_string(password) if password is not None else (None, None)
        handle = wintypes.HANDLE()
        try:
            status = open_policy(None, ctypes.byref(LsaObjectAttributes()), 0x20, ctypes.byref(handle))
            if status:
                raise ctypes.WinError(convert(status))
            try:
                status = store(handle, ctypes.byref(key), ctypes.byref(secret) if secret is not None else None)
                if status and not (password is None and convert(status) == 2):
                    raise ctypes.WinError(convert(status))
            finally:
                close(handle)
        finally:
            # Keep buffers alive during native call; best-effort clearing of the mutable copy.
            if secret_buffer is not None:
                ctypes.memset(secret_buffer, 0, ctypes.sizeof(secret_buffer))
            del key_buffer
