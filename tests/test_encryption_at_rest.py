"""Private data is encrypted in the database file; the app still reads plain values."""

import sys

import pytest
from sqlalchemy import create_engine, text

from backend.core.config import get_settings
from backend.database import Base, SessionLocal, encrypt_existing_rows, engine
from backend.models.encrypted import is_encrypted
from backend.models.entities import Conversation, FileVersion, Memory, Message, Reminder
from backend.security import vault

SECRET = "my bank pin hint is the dog's birthday"


def _raw(sql: str):
    with engine.connect() as connection:
        return connection.execute(text(sql)).scalar_one()


def test_chat_text_is_ciphertext_on_disk_and_plain_in_the_app(client):
    with SessionLocal() as db:
        conversation = Conversation(title="Private plans")
        db.add(conversation)
        db.flush()
        message = Message(conversation_id=conversation.id, role="user", content=SECRET)
        db.add(message)
        db.commit()
        message_id, conversation_id = message.id, conversation.id

    stored = _raw(f"SELECT content FROM messages WHERE id = '{message_id}'")
    assert is_encrypted(stored) and SECRET not in stored
    assert "Private plans" not in _raw(f"SELECT title FROM conversations WHERE id = '{conversation_id}'")
    with SessionLocal() as db:
        assert db.get(Message, message_id).content == SECRET
        assert db.get(Conversation, conversation_id).title == "Private plans"


def test_memory_reminders_and_file_copies_are_encrypted(client):
    from datetime import UTC, datetime

    with SessionLocal() as db:
        memory = Memory(content=SECRET)
        reminder = Reminder(owner_id="u1", text="call the doctor", due_at=datetime.now(UTC))
        version = FileVersion(call_id="c-enc", path="notes.txt", existed=True, previous=b"old diary entry")
        db.add_all([memory, reminder, version])
        db.commit()
        ids = memory.id, reminder.id, version.id

    assert SECRET not in _raw(f"SELECT content FROM memories WHERE id = '{ids[0]}'")
    assert "doctor" not in _raw(f"SELECT text FROM reminders WHERE id = '{ids[1]}'")
    assert b"diary" not in bytes(_raw(f"SELECT previous FROM file_versions WHERE id = '{ids[2]}'"))
    with SessionLocal() as db:
        assert db.get(Memory, ids[0]).content == SECRET
        assert db.get(Reminder, ids[1]).text == "call the doctor"
        assert db.get(FileVersion, ids[2]).previous == b"old diary entry"


def test_text_that_looks_like_the_marker_still_round_trips(client):
    with SessionLocal() as db:
        memory = Memory(content="enc1: not really encrypted")
        db.add(memory)
        db.commit()
        memory_id = memory.id
    with SessionLocal() as db:
        assert db.get(Memory, memory_id).content == "enc1: not really encrypted"


def test_rows_saved_before_encryption_are_rewritten_once_and_purged(scratch_dir):
    path = scratch_dir / "old.db"
    old = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(old)
    with old.begin() as connection:
        connection.execute(text("INSERT INTO conversations (id, title, created_at) VALUES ('c1', 'Old title', '2026-01-01')"))
        connection.execute(text("INSERT INTO messages (id, conversation_id, role, content, created_at) "
                                "VALUES ('m1', 'c1', 'user', :c, '2026-01-01')"), {"c": SECRET})
        connection.execute(text("INSERT INTO file_versions (id, call_id, path, existed, previous, created_at) "
                                "VALUES ('f1', 'k1', 'a.txt', 1, :b, '2026-01-01')"), {"b": b"old diary entry"})

    assert encrypt_existing_rows(old) == 3
    assert encrypt_existing_rows(old) == 0  # already done
    with old.connect() as connection:
        assert is_encrypted(connection.execute(text("SELECT content FROM messages")).scalar_one())
    with old.connect() as connection, SessionLocal(bind=connection) as db:
        assert db.get(Message, "m1").content == SECRET
        assert db.get(Conversation, "c1").title == "Old title"
        assert db.get(FileVersion, "f1").previous == b"old diary entry"
    old.dispose()
    # VACUUM ran, so the old plain text isn't left behind in free pages.
    data = path.read_bytes()
    assert SECRET.encode() not in data and b"old diary entry" not in data and b"Old title" not in data


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")
def test_the_key_file_is_locked_to_this_windows_account(scratch_dir, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setattr(get_settings(), "security_dir", scratch_dir)
    monkeypatch.setattr(get_settings(), "master_key", None)
    vault.forget_cached_key()
    try:
        # An older plain key file is wrapped in place and keeps decrypting old data.
        plain = Fernet.generate_key()
        (scratch_dir / "master.key").write_bytes(plain)
        old_token = Fernet(plain).encrypt(b"from before").decode()
        assert vault.decrypt_secret(old_token) == "from before"
        stored = (scratch_dir / "master.key").read_bytes()
        assert stored.startswith(vault.DPAPI_PREFIX) and plain not in stored
        vault.forget_cached_key()
        assert vault.decrypt_secret(old_token) == "from before"
    finally:
        vault.forget_cached_key()
