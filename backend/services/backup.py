"""Encrypted backups that can be restored on any computer with your passphrase.

Why: the master key is wrapped with Windows DPAPI, so if this Windows account is lost
(new PC, reinstall, an administrator resetting your password) the data can't be read.
A backup carries the database and the keys, encrypted with a key only your passphrase
opens.

How:
- ``setup`` (once, you type a passphrase): a random backup key is made. One copy is
  encrypted with your passphrase (scrypt, then AES-256-GCM) and written into every
  backup; another is encrypted with the master key so backups can run on a schedule
  without asking. The passphrase itself is never stored.
- ``create``: the SQLite database is copied into memory (no plain copy on disk), zipped
  with ``master.key`` and ``audit.key``, and encrypted with AES-256-GCM.
- ``restore``: needs only the backup file and the passphrase.

File layout: ``MAGIC``, one JSON header line, then the ciphertext. The header (kdf
settings, the passphrase-wrapped key, the nonce) is authenticated as associated data.
"""

import base64
import io
import json
import os
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from sqlalchemy.engine import make_url

from backend.core.config import get_settings
from backend.security import vault

MAGIC = b"PAIBACKUP1\n"
SUFFIX = ".paibackup"
MIN_PASSPHRASE = 12
KDF = {"n": 2**17, "r": 8, "p": 1}  # about 128 MB and a fraction of a second per try


class BackupError(RuntimeError):
    pass


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(text: str) -> bytes:
    return base64.b64decode(text)


def _security_dir() -> Path:
    directory = get_settings().security_dir.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _config_path() -> Path:
    return _security_dir() / "backup.json"


def backup_dir() -> Path:
    return Path(get_settings().backup_dir).resolve()


def _kek(passphrase: str, salt: bytes, kdf: dict) -> bytes:
    return Scrypt(salt=salt, length=32, n=kdf["n"], r=kdf["r"], p=kdf["p"]).derive(passphrase.encode())


def _seal(key: bytes, data: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad)


def _open(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(sealed[:12], sealed[12:], aad)


# --- setup -----------------------------------------------------------------------------

def is_set_up() -> bool:
    return _config_path().exists()


def set_up(passphrase: str) -> None:
    """Make a new backup key protected by this passphrase. Old backups keep their own."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise BackupError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    backup_key = AESGCM.generate_key(bit_length=256)
    salt = os.urandom(16)
    config = {
        "version": 1,
        "kdf": {**KDF, "salt": _b64(salt)},
        "wrapped_key": _b64(_seal(_kek(passphrase, salt, KDF), backup_key, b"backup-key")),
        "local_key": vault.encrypt_secret(_b64(backup_key)),
        "created_at": datetime.now(UTC).isoformat(),
    }
    path = _config_path()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, indent=2))
    os.replace(temporary, path)


def _config() -> dict:
    if not is_set_up():
        raise BackupError("Backups aren't set up yet. Run: python -m backend.backup setup")
    return json.loads(_config_path().read_text())


# --- create ----------------------------------------------------------------------------

def _database_path() -> Path:
    url = make_url(get_settings().database_url)
    if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
        raise BackupError("Backups support the local SQLite database only.")
    return Path(url.database).resolve()


def _snapshot(path: Path) -> bytes:
    """A consistent copy of the live database, made in memory."""
    source = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    target = sqlite3.connect(":memory:")
    try:
        source.backup(target)
        return target.serialize()
    finally:
        source.close()
        target.close()


def _payload() -> bytes:
    database = _snapshot(_database_path())
    audit_key = _security_dir() / "audit.key"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("assistant.db", database)
        archive.writestr("master.key", vault.raw_key())
        if audit_key.exists():
            archive.writestr("audit.key", audit_key.read_bytes())
        archive.writestr("manifest.json", json.dumps({
            "created_at": datetime.now(UTC).isoformat(),
            "database_bytes": len(database),
            "master_key_from_env": bool(get_settings().master_key),
        }))
    return buffer.getvalue()


def create_backup(directory: Path | None = None) -> Path:
    config = _config()
    backup_key = _unb64(vault.decrypt_secret(config["local_key"]))
    header = json.dumps({
        "version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "kdf": config["kdf"],
        "wrapped_key": config["wrapped_key"],
    }, separators=(",", ":")).encode()
    sealed = _seal(backup_key, _payload(), MAGIC + header)
    directory = (directory or backup_dir()).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    path = directory / f"assistant-{stamp}{SUFFIX}"
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(MAGIC + header + b"\n" + sealed)
    os.replace(temporary, path)
    return path


def list_backups(directory: Path | None = None) -> list[Path]:
    directory = directory or backup_dir()
    if not directory.exists():
        return []
    return sorted(directory.glob(f"assistant-*{SUFFIX}"))


def prune(keep: int, directory: Path | None = None) -> list[Path]:
    """Delete all but the newest ``keep`` backups. Returns what was deleted."""
    old = list_backups(directory)[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
    return old


# --- open, verify, restore -------------------------------------------------------------

def _read(path: Path, passphrase: str) -> dict[str, bytes]:
    data = Path(path).read_bytes()
    if not data.startswith(MAGIC):
        raise BackupError("That isn't an assistant backup file.")
    header, _, sealed = data[len(MAGIC):].partition(b"\n")
    info = json.loads(header)
    kdf = info["kdf"]
    try:
        backup_key = _open(_kek(passphrase, _unb64(kdf["salt"]), kdf), _unb64(info["wrapped_key"]), b"backup-key")
    except InvalidTag as exc:
        raise BackupError("Wrong passphrase.") from exc
    try:
        payload = _open(backup_key, sealed, MAGIC + header)
    except InvalidTag as exc:
        raise BackupError("The backup file is damaged or was changed.") from exc
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _check_database(database: bytes) -> dict:
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(database)
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("The database inside the backup is damaged.")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counts = {}
        for table in ("conversations", "messages", "memories", "reminders"):
            if table in tables:
                counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return counts
    finally:
        connection.close()


def verify(path: Path, passphrase: str) -> dict:
    """Open a backup fully and check its database. Returns row counts."""
    files = _read(path, passphrase)
    manifest = json.loads(files.get("manifest.json", b"{}"))
    return {"created_at": manifest.get("created_at"), **_check_database(files["assistant.db"])}


def restore(path: Path, passphrase: str) -> Path:
    """Put the backup's database and keys in place. Stop the assistant first.

    The current database, if any, is kept beside it as ``*.before-restore``.
    """
    files = _read(path, passphrase)
    _check_database(files["assistant.db"])
    target = _database_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        os.replace(target, target.with_name(target.name + ".before-restore"))
    temporary = target.with_suffix(".restoring")
    temporary.write_bytes(files["assistant.db"])
    os.replace(temporary, target)
    if not get_settings().master_key:
        vault.install_key(files["master.key"].strip())
    if "audit.key" in files:
        (_security_dir() / "audit.key").write_bytes(files["audit.key"])
    return target


# --- schedule --------------------------------------------------------------------------

def run_scheduled_backup(now: datetime | None = None) -> Path | None:
    """Called by the scheduler loop: back up when the newest backup is old enough."""
    settings = get_settings()
    if settings.backup_every_hours <= 0 or not is_set_up():
        return None
    now = now or datetime.now(UTC)
    existing = list_backups()
    if existing:
        newest = datetime.fromtimestamp(existing[-1].stat().st_mtime, UTC)
        if now - newest < timedelta(hours=settings.backup_every_hours):
            return None
    path = create_backup()
    prune(settings.backup_keep)
    return path
