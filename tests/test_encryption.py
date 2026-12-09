import base64
import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.crypto import PREFIX, reset_encryption_key_cache
from app.core.database import Base
from app.models.entities import ChatMessage, ChatSession, UserAccount


class EncryptionTests(unittest.TestCase):
    def setUp(self):
        reset_encryption_key_cache()
        self.key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        self.settings = SimpleNamespace(data_encryption_key=self.key)
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        reset_encryption_key_cache()

    def test_sensitive_columns_are_encrypted_at_rest_and_decrypted_on_read(self):
        with patch("app.core.crypto.get_settings", return_value=self.settings):
            user = UserAccount(username="enc-user", display_name="Encrypted", password_hash="x")
            self.db.add(user)
            self.db.commit()
            session = ChatSession(public_id=uuid.uuid4().hex, user_id=user.id, title="private title")
            self.db.add(session)
            self.db.commit()
            self.db.refresh(session)
            self.db.add(ChatMessage(user_id=user.id, session_id=session.id, role="USER", content="secret message"))
            self.db.commit()

            raw_session = self.db.execute(
                text("SELECT title FROM chat_sessions WHERE id = :id"), {"id": session.id}
            ).scalar_one()
            raw_message = self.db.execute(text("SELECT content FROM chat_messages")).scalar_one()
            self.assertTrue(raw_session.startswith(PREFIX))
            self.assertTrue(raw_message.startswith(PREFIX))

            loaded = self.db.query(ChatMessage).one()
            self.assertEqual(loaded.content, "secret message")
            self.assertEqual(self.db.query(ChatSession).one().title, "private title")


if __name__ == "__main__":
    unittest.main()
