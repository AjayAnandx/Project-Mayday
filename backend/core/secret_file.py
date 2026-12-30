"""Small JSON secrets (OAuth tokens) encrypted at rest with Windows DPAPI, current-user scope (FRD 13.2/13.7).

Only the Windows account that wrote a file can read it, and a copy taken off this PC is useless. Plain JSON
files from before stay readable, so turning encryption on needs no migration step: each file is encrypted
the next time it is written. Off Windows, or with gmail.encrypt_tokens false, files are written as plain JSON.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

MAGIC = "DPAPI1:"
_ENTROPY = b"Mayday gmail token v1"     # app-specific: another program's DPAPI blob will not open here


def _crypt(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]

    def blob(b: bytes):
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.c_void_p)), buf      # keep buf alive with the blob

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    P = ctypes.POINTER(BLOB)
    fn.argtypes = [P, wintypes.LPCWSTR if protect else ctypes.c_void_p, P,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, P]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    (src, _k1), (ent, _k2), out = blob(data), blob(_ENTROPY), BLOB()
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN; never CRYPTPROTECT_LOCAL_MACHINE (any local user could decrypt)
    if not fn(ctypes.byref(src), "mayday" if protect else None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise OSError(f"DPAPI {'protect' if protect else 'unprotect'} failed (error {ctypes.GetLastError()}): "
                      "the file was written by another Windows account")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def available() -> bool:
    return sys.platform == "win32"


def read_json(path: Path) -> dict:
    text = Path(path).read_text(encoding="utf-8").strip()
    if text.startswith(MAGIC):
        return json.loads(_crypt(base64.b64decode(text[len(MAGIC):]), protect=False).decode("utf-8"))
    return json.loads(text)


def write_json(path: Path, data: dict, encrypt: bool) -> None:
    raw = json.dumps(data, indent=2)
    if encrypt and available():
        raw = MAGIC + base64.b64encode(_crypt(raw.encode("utf-8"), protect=True)).decode("ascii")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(raw, encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, p)  # atomic: a crash never leaves an empty or half-written token
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def is_encrypted(path: Path) -> bool:
    try:
        return Path(path).read_text(encoding="utf-8").startswith(MAGIC)
    except OSError:
        return False
