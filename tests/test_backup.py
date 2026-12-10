"""Encrypted backups: only the passphrase opens them, and a restore brings everything back."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.core.config import get_settings
from backend.database import Base
from backend.models.entities import Conversation, Message
from backend.security import vault
from backend.services import backup

PASSPHRASE = "correct horse battery staple"
SECRET = "the spare key is under the blue flowerpot"


@pytest.fixture
def home(scratch_dir, monkeypatch):
    """A file database with one encrypted message, its own keys and backup folder."""
    settings = get_settings()
    database = scratch_dir / "assistant.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{database.as_posix()}")
    monkeypatch.setattr(settings, "security_dir", scratch_dir / "security")
    monkeypatch.setattr(settings, "master_key", None)
    monkeypatch.setattr(settings, "backup_dir", str(scratch_dir / "backups"))
    monkeypatch.setattr(backup, "KDF", {"n": 2**10, "r": 8, "p": 1})  # fast for tests
    vault.forget_cached_key()
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(id="c1", title="House")
        db.add_all([conversation, Message(id="m1", conversation_id="c1", role="user", content=SECRET)])
        db.commit()
    engine.dispose()
    yield database
    vault.forget_cached_key()


def _read_message(database) -> str:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        with Session(engine) as db:
            return db.get(Message, "m1").content
    finally:
        engine.dispose()


def test_backup_hides_everything_and_restores_on_a_fresh_computer(home):
    backup.set_up(PASSPHRASE)
    path = backup.create_backup()
    data = path.read_bytes()
    master = vault.raw_key()
    assert SECRET.encode() not in data and master not in data and b"House" not in data
    assert PASSPHRASE.encode() not in data
    assert PASSPHRASE not in (get_settings().security_dir / "backup.json").read_text()

    assert backup.verify(path, PASSPHRASE)["messages"] == 1

    # A "new computer": no database, no keys.
    home.unlink()
    for name in ("master.key", "audit.key", "backup.json"):
        (get_settings().security_dir / name).unlink(missing_ok=True)
    vault.forget_cached_key()

    backup.restore(path, PASSPHRASE)
    assert vault.raw_key() == master
    assert _read_message(home) == SECRET


def test_restore_keeps_the_current_database_aside(home):
    backup.set_up(PASSPHRASE)
    path = backup.create_backup()
    backup.restore(path, PASSPHRASE)
    assert home.with_name("assistant.db.before-restore").exists()


def test_wrong_passphrase_and_tampering_are_refused(home):
    backup.set_up(PASSPHRASE)
    path = backup.create_backup()
    with pytest.raises(backup.BackupError, match="Wrong passphrase"):
        backup.verify(path, "not the passphrase at all")
    data = bytearray(path.read_bytes())
    data[-20] ^= 1
    path.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError, match="damaged"):
        backup.verify(path, PASSPHRASE)
    with pytest.raises(backup.BackupError, match="isn't an assistant backup"):
        (path.parent / "other.paibackup").write_bytes(b"hello")
        backup.verify(path.parent / "other.paibackup", PASSPHRASE)


def test_short_passphrase_and_missing_setup_are_explained(home):
    with pytest.raises(backup.BackupError, match="at least"):
        backup.set_up("short")
    with pytest.raises(backup.BackupError, match="aren't set up"):
        backup.create_backup()
    assert backup.run_scheduled_backup() is None


def test_scheduled_backups_run_once_per_period_and_keep_the_newest(home, monkeypatch):
    backup.set_up(PASSPHRASE)
    monkeypatch.setattr(get_settings(), "backup_keep", 2)
    assert backup.run_scheduled_backup() is not None
    assert backup.run_scheduled_backup() is None  # not due yet
    for _ in range(2):
        newest = backup.list_backups()[-1]
        old = (datetime.now(UTC) - timedelta(hours=25)).timestamp()
        os.utime(newest, (old, old))
        assert backup.run_scheduled_backup() is not None
    assert len(backup.list_backups()) == 2


def test_turning_the_schedule_off(home, monkeypatch):
    backup.set_up(PASSPHRASE)
    monkeypatch.setattr(get_settings(), "backup_every_hours", 0)
    assert backup.run_scheduled_backup() is None


def test_command_line_create_and_list(home, capsys):
    from backend.backup import main

    backup.set_up(PASSPHRASE)
    assert main(["create"]) == 0
    assert main(["list"]) == 0
    assert "paibackup" in capsys.readouterr().out
