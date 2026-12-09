from __future__ import annotations

import base64
import logging
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings


logger = logging.getLogger(__name__)
PREFIX = "enc:v1:"
ASSOCIATED_DATA = b"mindbridge-db-v1"


@lru_cache(maxsize=4)
def _decode_key(raw: str) -> bytes | None:
    value = (raw or "").strip()
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        key = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        logger.warning("DATA_ENCRYPTION_KEY is not valid urlsafe base64; encryption disabled")
        return None
    if len(key) not in {32, 48, 64}:
        logger.warning("DATA_ENCRYPTION_KEY must decode to 32, 48 or 64 bytes; encryption disabled")
        return None
    return key


def encryption_key() -> bytes | None:
    return _decode_key(get_settings().data_encryption_key)


def reset_encryption_key_cache() -> None:
    _decode_key.cache_clear()


class EncryptedText(TypeDecorator):
    """Deterministic authenticated encryption for sensitive text columns.

    Encryption is opt-in via DATA_ENCRYPTION_KEY. Existing plaintext rows are
    read as-is and re-encrypted on their next write. Deterministic AES-SIV keeps
    equality lookups working, at the cost of leaking equality patterns.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        text = str(value)
        key = encryption_key()
        if key is None or text.startswith(PREFIX):
            return text
        token = AESSIV(key).encrypt(text.encode("utf-8"), [ASSOCIATED_DATA])
        return PREFIX + base64.urlsafe_b64encode(token).decode("ascii")

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        text = str(value)
        if not text.startswith(PREFIX):
            return text
        key = encryption_key()
        if key is None:
            return text
        try:
            raw = base64.urlsafe_b64decode(text[len(PREFIX):].encode("ascii"))
            return AESSIV(key).decrypt(raw, [ASSOCIATED_DATA]).decode("utf-8")
        except Exception:
            logger.warning("Failed to decrypt a database field; returning ciphertext placeholder")
            return "[无法解密]"
