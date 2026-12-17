"""Store API secrets using the current Windows account's DPAPI protection.

The encrypted blob is user- and machine-specific. No portable credential export.
"""
from __future__ import annotations
import os
from pathlib import Path
from .models import config_directory


def _crypt(data: bytes, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Credential persistence requires Windows DPAPI")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    def blob(data_: bytes):
        backing = ctypes.create_string_buffer(data_)
        return DATA_BLOB(len(data_), ctypes.cast(backing, ctypes.POINTER(ctypes.c_byte))), backing

    input_blob, backing = blob(data)
    output_blob = DATA_BLOB()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB)]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    if decrypt:
        ok = crypt32.CryptUnprotectData(ctypes.byref(input_blob), None, None,
                                         None, None, 0, ctypes.byref(output_blob))
    else:
        ok = crypt32.CryptProtectData(ctypes.byref(input_blob), "PiShock Bridge API key",
                                       None, None, None, 0, ctypes.byref(output_blob))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows credential protection failed")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        # ctypes defaults to 32-bit int returns; set pointer types on 64-bit Windows.
        local_free = ctypes.windll.kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
        local_free(ctypes.cast(output_blob.pbData, ctypes.c_void_p))


def secret_path() -> Path:
    return config_directory() / "credential.dpapi"


def store_api_key(value: str) -> None:
    if not value:
        raise ValueError("Cannot save an empty API key")
    path = secret_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    encrypted = _crypt(value.encode("utf-8"), decrypt=False)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(encrypted)
    os.replace(temp, path)


def load_api_key() -> str:
    path = secret_path()
    if not path.exists():
        return ""
    return _crypt(path.read_bytes(), decrypt=True).decode("utf-8")


def clear_api_key() -> None:
    secret_path().unlink(missing_ok=True)


# ------------------------------------------------------------------ other secrets (e.g. the Open WebUI key)
def _secret_file(name: str) -> Path:
    if not name.isidentifier():
        raise ValueError("secret names are plain identifiers")
    return config_directory() / f"{name}.dpapi"


def store_secret(name: str, value: str) -> None:
    if not value:
        raise ValueError("Cannot save an empty secret")
    path = _secret_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(_crypt(value.encode("utf-8"), decrypt=False))
    os.replace(temp, path)


def load_secret(name: str) -> str:
    path = _secret_file(name)
    if not path.exists():
        return ""
    return _crypt(path.read_bytes(), decrypt=True).decode("utf-8")


def clear_secret(name: str) -> None:
    _secret_file(name).unlink(missing_ok=True)
