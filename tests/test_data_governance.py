import unittest
import uuid
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from app.core.enums import EmotionLabel, IntentType, RiskLevel
from app.models.entities import AgentRunTrace, ChatMessage, ChatSession, PsychologicalReport, RiskCase, UserAccount
from app.services.data_governance import DataGovernanceService


class DataGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = Settings(_env_file=None, admin_read_audit_enabled=True)
        self.user = UserAccount(username="erase-me", display_name="Erase Me", password_hash="x")
        self.user.roles = {"ROLE_USER"}
        self.db.add(self.user)
        self.db.commit()
        self.session = ChatSession(public_id=uuid.uuid4().hex, user_id=self.user.id, title="private title")
        self.db.add(self.session)
        self.db.commit()
        self.db.refresh(self.session)
        self.db.add(ChatMessage(user_id=self.user.id, session_id=self.session.id, role="USER", content="secret chat"))
        self.report = PsychologicalReport(
            user_id=self.user.id,
            session_id=self.session.id,
            content="secret report",
            intent=IntentType.RISK.value,
            emotion=EmotionLabel.HIGH_RISK.value,
            emotion_score=4.0,
            risk_level=RiskLevel.HIGH.value,
            confidence=0.9,
            summary="secret summary",
        )
        self.db.add(self.report)
        self.db.commit()
        self.db.refresh(self.report)
        self.db.add(
            RiskCase(
                report_id=self.report.id,
                risk_level=RiskLevel.HIGH.value,
                status="OPEN",
                owner="counselor",
                summary="secret case",
                handoff_summary="secret handoff",
            )
        )
        self.db.add(
            AgentRunTrace(
                user_id=self.user.id,
                session_id=self.session.id,
                report_id=self.report.id,
                intent=IntentType.RISK.value,
                risk_level=RiskLevel.HIGH.value,
                original_input="secret input",
                sanitized_input="secret input",
            )
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_erasure_redacts_chat_reports_cases_and_traces(self):
        with patch("app.services.data_governance.RedisShortTermMemoryStore") as store_cls:
            store_cls.return_value.client = None
            result = DataGovernanceService(self.db, self.settings).erase_student_data(self.user)

        self.assertEqual(result["messages"], 1)
        self.assertEqual(self.db.query(ChatMessage).count(), 0)
        self.db.refresh(self.session)
        self.assertEqual(self.session.title, "[已删除]")
        self.db.refresh(self.report)
        self.assertEqual(self.report.content, "[已按学生请求删除]")
        self.assertEqual(self.report.summary, "[已按学生请求删除]")
        case = self.db.query(RiskCase).one()
        self.assertEqual(case.summary, "[已按学生请求删除]")
        trace = self.db.query(AgentRunTrace).one()
        self.assertEqual(trace.original_input, "[已按学生请求删除]")
        self.assertEqual(trace.response_messages_json, "[]")


if __name__ == "__main__":
    unittest.main()
