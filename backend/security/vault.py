"""Local encryption key and helpers.

The key encrypts stored secrets and, through ``backend.models.encrypted``, your chats,
memory, reminders, tasks and tool results in the database.

Where the key lives:
- ``ASSISTANT_MASTER_KEY`` set: the key is derived from it and never written to disk.
- On Windows: ``.security/master.key`` holds the key wrapped with DPAPI, so only your
  Windows account on this computer can unwrap it. Nothing system-wide is changed
  (no BitLocker, no settings). A plain key file from an older version is wrapped in
  place the first time it is read.
- Elsewhere: a plain key file readable only by its owner (mode 600).
"""

import base64
import ctypes
import hashlib
import os
import sys
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from backend.core.config import get_settings

DPAPI_PREFIX = b"dpapi:"
_ENTROPY = b"personal-ai master key v1"
_lock = threading.Lock()
_cache: dict[tuple, Fernet] = {}


class VaultError(RuntimeError):
    pass


def _key_file() -> Path:
    directory = get_settings().security_dir.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "master.key"


# --- Windows DPAPI (CryptProtectData), via ctypes so no extra package is needed ---------

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    source, _keep = _blob(data)
    entropy, _keep_entropy = _blob(_ENTROPY)
    out = _Blob()
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ui_forbidden = 0x1
    ok = call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, ui_forbidden, ctypes.byref(out))
    if not ok:
        raise VaultError("Windows could not unlock the master key. It only opens for the Windows "
                         "account that created it.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def dpapi_available() -> bool:
    return sys.platform == "win32"


def _write_private(path: Path, data: bytes) -> None:
    """Write via a temporary file and rename, so a crash never leaves half a key."""
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, path)


def _load_key_file(path: Path) -> bytes:
    if not path.exists():
        key = Fernet.generate_key()
        stored = DPAPI_PREFIX + base64.b64encode(_dpapi(key, True)) if dpapi_available() else key
        _write_private(path, stored)
        return key
    stored = path.read_bytes().strip()
    if stored.startswith(DPAPI_PREFIX):
        if not dpapi_available():
            raise VaultError("This master key was locked with Windows DPAPI and can only be opened on Windows.")
        key = _dpapi(base64.b64decode(stored[len(DPAPI_PREFIX):]), False)
    else:
        key = stored
        if len(key) == 44 and dpapi_available():
            wrapped = DPAPI_PREFIX + base64.b64encode(_dpapi(key, True))
            if _dpapi(base64.b64decode(wrapped[len(DPAPI_PREFIX):]), False) == key:
                _write_private(path, wrapped)
    if len(key) != 44:
        raise VaultError("The local master key file is invalid.")
    return key


def raw_key() -> bytes:
    """The unwrapped key (44 bytes, urlsafe base64). Only for encrypted backups."""
    configured = get_settings().master_key
    if configured:
        return base64.urlsafe_b64encode(hashlib.sha256(configured.encode()).digest())
    return _load_key_file(_key_file())


def install_key(key: bytes) -> None:
    """Replace the key file with this key (wrapped with DPAPI on Windows). Used by restore."""
    if len(key) != 44:
        raise VaultError("That isn't a valid master key.")
    path = _key_file()
    stored = DPAPI_PREFIX + base64.b64encode(_dpapi(key, True)) if dpapi_available() else key
    _write_private(path, stored)
    forget_cached_key()


def _fernet() -> Fernet:
    configured = get_settings().master_key
    cache_key = ("env", hashlib.sha256(configured.encode()).hexdigest()) if configured else ("file", str(_key_file()))
    with _lock:
        cached = _cache.get(cache_key)
        if cached is None:
            cached = _cache[cache_key] = Fernet(raw_key())
        return cached


def forget_cached_key() -> None:
    """For tests and key changes: read the key again on next use."""
    with _lock:
        _cache.clear()


def encrypt_bytes(value: bytes) -> bytes:
    return _fernet().encrypt(value)


def decrypt_bytes(token: bytes) -> bytes:
    try:
        return _fernet().decrypt(token)
    except InvalidToken as exc:
        raise VaultError("Decryption failed; the key does not match.") from exc


def encrypt_secret(value: str) -> str:
    return encrypt_bytes(value.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    return decrypt_bytes(ciphertext.encode()).decode()
