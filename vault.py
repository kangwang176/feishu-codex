"""Single profile, protected with Windows current-user DPAPI."""
import ctypes as c
import json
import os
import tempfile
from ctypes import wintypes as w
from pathlib import Path


class Blob(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.c_void_p)]


crypt = c.WinDLL("crypt32", use_last_error=True)
free = c.WinDLL("kernel32", use_last_error=True).LocalFree
free.argtypes = [c.c_void_p]
free.restype = c.c_void_p


def transform(data, decrypt=False):
    buf = c.create_string_buffer(data)
    source = Blob(len(data), c.addressof(buf))
    result = Blob()
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p,
                   c.c_void_p, w.DWORD, c.POINTER(Blob)]
    fn.restype = w.BOOL
    # CRYPTPROTECT_UI_FORBIDDEN. Never use CRYPTPROTECT_LOCAL_MACHINE.
    if not fn(c.byref(source), None, None, None, None, 1, c.byref(result)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(result.data, result.size)
    finally:
        c.memset(result.data, 0, result.size)
        free(result.data)


def load(path):
    profile = json.loads(transform(path.read_bytes(), decrypt=True))
    if not (isinstance(profile, list) and len(profile) == 3 and
            all(isinstance(s, str) and s.strip() for s in profile)
            and profile[0].startswith("cli_")):
        raise ValueError("Invalid profile")
    return tuple(profile)


def save(path, app, secret, owner):
    payload = transform(json.dumps([app, secret, owner]).encode())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    try:
        if load(temp) != (app, secret, owner):
            raise ValueError("Verification failed")
        temp.rename(path)  # Windows refuses to replace an existing binding.
    finally:
        temp.unlink(missing_ok=True)
