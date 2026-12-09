import hashlib
import unittest

from pydantic import ValidationError

from app.core.security import (
    PBKDF2_ALGORITHM,
    hash_password,
    password_needs_rehash,
    verify_password,
)
from app.schemas.dtos import ChatRequest, KnowledgeIngestRequest


class PasswordHashingTests(unittest.TestCase):
    def test_passwords_use_salted_pbkdf2(self):
        first = hash_password("same-password")
        second = hash_password("same-password")

        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith(PBKDF2_ALGORITHM))
        self.assertTrue(verify_password("same-password", first))
        self.assertFalse(verify_password("wrong-password", first))
        self.assertFalse(password_needs_rehash(first))

    def test_legacy_sha256_still_verifies_and_is_marked_for_rehash(self):
        legacy = hashlib.sha256(b"legacy-pass").hexdigest()

        self.assertTrue(verify_password("legacy-pass", legacy))
        self.assertTrue(password_needs_rehash(legacy))


class InputValidationTests(unittest.TestCase):
    def test_blank_chat_message_is_rejected(self):
        with self.assertRaises(ValidationError):
            ChatRequest(message="   ")

    def test_oversized_chat_message_is_rejected(self):
        with self.assertRaises(ValidationError):
            ChatRequest(message="x" * 4001)

    def test_knowledge_source_is_bounded(self):
        with self.assertRaises(ValidationError):
            KnowledgeIngestRequest(source="s" * 257, content="valid")


if __name__ == "__main__":
    unittest.main()
