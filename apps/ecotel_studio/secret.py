"""Keeps the SIP password with Windows' own per-user encryption (DPAPI)."""
from __future__ import annotations

import base64
import sys


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), Blob()
    crypt, kernel = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32")
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    call = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not call(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)):
        raise OSError(ctypes.get_last_error(), "DPAPI failed")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


def seal(password: str) -> str:
    """'' where no protection is available: then the password is not saved."""
    if not password or sys.platform != "win32":
        return ""
    try:
        return base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode("ascii")
    except OSError:
        return ""


def unseal(text: str) -> str:
    if not text or sys.platform != "win32":
        return ""
    try:
        return _dpapi(base64.b64decode(text), False).decode("utf-8")
    except (OSError, ValueError):
        return ""  # e.g. settings copied from another PC or user
