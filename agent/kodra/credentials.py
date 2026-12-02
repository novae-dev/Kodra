"""Small Windows Credential Manager wrapper for provider API keys."""
import ctypes
import os
from ctypes import wintypes


_TARGET_PREFIX = "Kodra/provider/"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_CRED_PERSIST_SESSION = 1


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


def _api():
    if os.name != "nt":
        raise OSError("Persistent provider credentials use Windows Credential Manager and are available only on Windows.")
    return ctypes.WinDLL("Advapi32.dll", use_last_error=True)


def _target(provider: str) -> str:
    clean = provider.strip().lower()
    if not clean or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for ch in clean):
        raise ValueError("Invalid provider name")
    return _TARGET_PREFIX + clean


def get_credential(provider: str) -> str | None:
    api = _api()
    pointer = ctypes.POINTER(_Credential)()
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential))]
    api.CredReadW.restype = wintypes.BOOL
    if not api.CredReadW(_target(provider), _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == 1168:  # ERROR_NOT_FOUND
            return None
        raise ctypes.WinError(error)
    try:
        item = pointer.contents
        return ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize).decode("utf-8")
    finally:
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree(pointer)


def set_credential(provider: str, secret: str) -> None:
    if not secret or "\x00" in secret:
        raise ValueError("Credential must be non-empty and contain no NUL characters")
    api = _api()
    encoded = secret.encode("utf-8")
    blob = (ctypes.c_byte * len(encoded)).from_buffer_copy(encoded)
    item = _Credential()
    item.Type = _CRED_TYPE_GENERIC
    item.TargetName = _target(provider)
    item.CredentialBlobSize = len(encoded)
    item.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_byte))
    item.Persist = _CRED_PERSIST_LOCAL_MACHINE
    item.UserName = provider.lower()
    api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    if not api.CredWriteW(ctypes.byref(item), 0):
        error = ctypes.get_last_error()
        if error != 1312:
            raise ctypes.WinError(error)
        # Managed logon sessions may reject durable credentials. Fall back to
        # a per-logon credential, which still survives PowerShell restarts.
        item.Persist = _CRED_PERSIST_SESSION
        if not api.CredWriteW(ctypes.byref(item), 0):
            raise ctypes.WinError(ctypes.get_last_error())


def delete_credential(provider: str) -> bool:
    api = _api()
    api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    api.CredDeleteW.restype = wintypes.BOOL
    if api.CredDeleteW(_target(provider), _CRED_TYPE_GENERIC, 0):
        return True
    error = ctypes.get_last_error()
    if error == 1168:
        return False
    raise ctypes.WinError(error)
