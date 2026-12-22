import ctypes
from ctypes import wintypes

import pytest

from windows_manager.autologin import ConfigurationError
from windows_manager.windows import LsaString, WindowsBackend, _lsa_string


class NativeFunction:
    def __init__(self, implementation):
        self.implementation = implementation

    def __call__(self, *args):
        return self.implementation(*args)


def test_lsa_unicode_string_uses_utf16_byte_length():
    value = "a\U0001f600"
    structure, buffer = _lsa_string(value)
    assert structure.Length == 6
    assert structure.MaximumLength == 8
    assert ctypes.string_at(structure.Buffer, structure.Length) == value.encode("utf-16-le")
    assert buffer.raw[-2:] == b"\x00\x00"


def test_lsa_string_rejects_oversized_password():
    with pytest.raises(ConfigurationError, match="LSA string length"):
        _lsa_string("x" * 32767)


def test_non_windows_platform_rejected(monkeypatch):
    monkeypatch.setattr("windows_manager.windows.sys.platform", "linux")
    with pytest.raises(ConfigurationError, match="native Windows"):
        WindowsBackend()


@pytest.mark.parametrize("password", ["test-password", None])
def test_lsa_store_contract_with_mock_native_api(password):
    from types import SimpleNamespace

    backend = object.__new__(WindowsBackend)
    calls = []

    def open_policy(system, attributes, access, out):
        assert system is None
        assert access == 0x20
        ctypes.cast(out, ctypes.POINTER(wintypes.HANDLE)).contents.value = 123
        calls.append("open")
        return 0

    def store(handle, key, secret):
        assert handle.value == 123
        name = ctypes.cast(key, ctypes.POINTER(LsaString)).contents
        assert ctypes.string_at(name.Buffer, name.Length).decode("utf-16-le") == "DefaultPassword"
        if password is None:
            assert secret is None
        else:
            value = ctypes.cast(secret, ctypes.POINTER(LsaString)).contents
            assert ctypes.string_at(value.Buffer, value.Length).decode("utf-16-le") == password
        calls.append("store")
        return 0

    def close(handle):
        assert handle.value == 123
        calls.append("close")
        return 0

    backend.advapi = SimpleNamespace(LsaOpenPolicy=NativeFunction(open_policy),
                                     LsaStorePrivateData=NativeFunction(store), LsaClose=NativeFunction(close),
                                     LsaNtStatusToWinError=NativeFunction(lambda status: status))
    backend.store_password(password)
    assert calls == ["open", "store", "close"]
