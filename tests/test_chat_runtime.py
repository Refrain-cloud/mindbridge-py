import unittest
import uuid
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.harness import MindBridgeAgentHarness
from app.core.config import Settings
from app.core.database import Base
from app.core.enums import IntentType, MessageRole
from app.models.entities import ChatMessage, ChatSession, UserAccount
from app.schemas.dtos import ChatRequest


class ChatRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.user = UserAccount(username="student-chat", display_name="Chat Student", password_hash="x")
        self.user.roles = {"ROLE_USER"}
        self.db.add(self.user)
        self.db.commit()
        self.session = ChatSession(public_id=uuid.uuid4().hex, user_id=self.user.id, title="history")
        self.db.add(self.session)
        self.db.commit()
        self.db.refresh(self.session)
        self.settings = Settings(
            _env_file=None,
            ai_provider="mock",
            database_url="sqlite:///:memory:",
            knowledge_vector_enabled=False,
            knowledge_vector_required=False,
            tool_queue_enabled=False,
        )

    def tearDown(self):
        self.db.close()

    def _add_message(self, role: str, content: str):
        self.db.add(ChatMessage(user_id=self.user.id, session_id=self.session.id, role=role, content=content))
        self.db.commit()

    def test_normal_chat_prompt_includes_bounded_history(self):
        with patch("app.services.memory._shared_redis_client", return_value=None):
            self._add_message(MessageRole.USER.value, "帮我解释一下 Python 的列表推导式")
            self._add_message(MessageRole.ASSISTANT.value, "列表推导式是 [x for x in items]。")
            outcome = MindBridgeAgentHarness(self.db, self.settings).run(
                self.user,
                ChatRequest(message="那再给我举个例子", sessionId=self.session.public_id),
            )

        self.assertEqual(outcome.intent, IntentType.CHAT)
        prompt_text = "\n".join(message.content for message in outcome.response_messages)
        self.assertIn("列表推导式", prompt_text)
        self.assertIn("那再给我举个例子", prompt_text)
        # The current message must appear once, not twice.
        self.assertEqual(prompt_text.count("那再给我举个例子"), 1)

    def test_high_risk_turn_uses_deterministic_crisis_answer(self):
        with patch("app.services.memory._shared_redis_client", return_value=None):
            outcome = MindBridgeAgentHarness(self.db, self.settings).run(
                self.user,
                ChatRequest(message="我想死，帮帮我", sessionId=self.session.public_id),
            )

        self.assertEqual(outcome.intent.value, "RISK")
        self.assertEqual(outcome.risk_level, "HIGH")
        self.assertIsNotNone(outcome.direct_response)
        self.assertIn("联系", outcome.direct_response)
        self.assertIn("安全", outcome.direct_response)


if __name__ == "__main__":
    unittest.main()
