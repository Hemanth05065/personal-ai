"""Column types that store values encrypted with the local master key.

The model code reads and writes plain values; only ciphertext reaches the database file.
Each value is encrypted separately (Fernet: AES-128-CBC with an HMAC-SHA256 check), so
nothing can be searched or compared inside SQL; filter on other columns instead.

Values written before encryption existed have no marker and are returned as they are
until ``backend.database.encrypt_existing_rows`` rewrites them.
"""

from sqlalchemy import LargeBinary, Text
from sqlalchemy.types import TypeDecorator

from backend.security.vault import decrypt_bytes, decrypt_secret, encrypt_bytes, encrypt_secret

PREFIX = "enc1:"
BYTES_PREFIX = PREFIX.encode()
# Every Fernet token starts like this (version byte 0x80, then a timestamp), so text
# that merely begins with "enc1:" is never mistaken for ciphertext.
_MARKER = PREFIX + "gAAAAA"
_BYTES_MARKER = _MARKER.encode()


def is_encrypted(value: str | bytes | memoryview | None) -> bool:
    if value is None:
        return True
    if isinstance(value, memoryview):
        value = bytes(value)
    return value.startswith(_BYTES_MARKER if isinstance(value, bytes) else _MARKER)


def encrypt_text(value: str) -> str:
    return PREFIX + encrypt_secret(value)


def encrypt_blob(value: bytes) -> bytes:
    return BYTES_PREFIX + encrypt_bytes(bytes(value))


class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt_text(value)

    def process_result_value(self, value, dialect):
        if value is None or not is_encrypted(value):
            return value
        return decrypt_secret(value[len(PREFIX):])


class EncryptedBytes(TypeDecorator):
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt_blob(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        value = bytes(value)
        if not is_encrypted(value):
            return value
        return decrypt_bytes(value[len(BYTES_PREFIX):])
