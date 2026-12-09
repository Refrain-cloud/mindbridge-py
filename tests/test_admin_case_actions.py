import base64
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import router
from app.core.config import Settings
from app.core.database import Base, get_db
from app.core.enums import EmotionLabel, IntentType, RiskCaseStatus, RiskLevel
from app.core.security import hash_password
from app.models.entities import ChatSession, PsychologicalReport, RiskCase, ToolAuditRecord, UserAccount
from app.services.tool_governance import ALERT_ACK_TOOL, CASE_NOTE_ADD_TOOL
from app.services.tools import ToolOrchestrationService


class AdminCaseActionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

        self.admin = UserAccount(
            username="admin-test",
            display_name="Admin Test",
            password_hash=hash_password("admin-pass"),
            roles_csv="ROLE_ADMIN,ROLE_USER",
        )
        self.student = UserAccount(
            username="student-test",
            display_name="Student Test",
            password_hash=hash_password("student-pass"),
            roles_csv="ROLE_USER",
        )
        self.db.add_all([self.admin, self.student])
        self.db.commit()

        session = ChatSession(public_id="case-session", title="risk case", user_id=self.student.id)
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)

        self.report = PsychologicalReport(
            user_id=self.student.id,
            session_id=session.id,
            content="我不想活了，想结束生命。",
            intent=IntentType.RISK.value,
            emotion=EmotionLabel.HIGH_RISK.value,
            emotion_score=4.0,
            risk_level=RiskLevel.HIGH.value,
            confidence=0.95,
            summary="检测到明确高风险表达",
        )
        self.db.add(self.report)
        self.db.commit()
        self.db.refresh(self.report)

        self.case = RiskCase(
            report_id=self.report.id,
            risk_level=RiskLevel.HIGH.value,
            status=RiskCaseStatus.OPEN.value,
            owner="counselor@example.com",
            summary=self.report.summary,
            handoff_summary="立即确认学生当前位置与安全。",
        )
        self.db.add(self.case)
        self.db.commit()
        self.db.refresh(self.case)

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.engine.dispose()

    @staticmethod
    def auth(username: str, password: str) -> dict[str, str]:
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def test_admin_can_acknowledge_case(self):
        response = self.client.post(
            f"/api/admin/cases/{self.case.id}/acknowledge",
            headers=self.auth("admin-test", "admin-pass"),
            json={"note": "已联系学生，正在跟进。"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["case"]["status"], RiskCaseStatus.ACKNOWLEDGED.value)
        self.assertEqual(body["case"]["acknowledgedBy"], "Admin Test")
        self.assertEqual(len(body["notes"]), 1)
        self.assertEqual(body["notes"][0]["note"], "已联系学生，正在跟进。")
        audit = self.db.query(ToolAuditRecord).filter(ToolAuditRecord.tool_name == ALERT_ACK_TOOL).one()
        self.assertTrue(audit.allowed)
        self.assertEqual(audit.status, "SUCCESS")

    def test_repeated_acknowledge_without_note_is_idempotent(self):
        headers = self.auth("admin-test", "admin-pass")
        first = self.client.post(f"/api/admin/cases/{self.case.id}/acknowledge", headers=headers, json={"note": ""})
        second = self.client.post(f"/api/admin/cases/{self.case.id}/acknowledge", headers=headers, json={"note": ""})

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(len(first.json()["notes"]), 1)
        self.assertEqual(len(second.json()["notes"]), 1)

    def test_student_cannot_acknowledge_case(self):
        response = self.client.post(
            f"/api/admin/cases/{self.case.id}/acknowledge",
            headers=self.auth("student-test", "student-pass"),
            json={"note": "越权"},
        )

        self.assertEqual(response.status_code, 403)

    def test_missing_case_returns_404(self):
        response = self.client.post(
            "/api/admin/cases/99999/acknowledge",
            headers=self.auth("admin-test", "admin-pass"),
            json={"note": ""},
        )

        self.assertEqual(response.status_code, 404)

    def test_admin_can_add_note_and_empty_note_is_rejected(self):
        headers = self.auth("admin-test", "admin-pass")
        response = self.client.post(
            f"/api/admin/cases/{self.case.id}/notes",
            headers=headers,
            json={"note": "已安排明天上午复访。"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["notes"]), 1)
        self.assertEqual(response.json()["notes"][0]["actor"], "Admin Test")
        audit = self.db.query(ToolAuditRecord).filter(ToolAuditRecord.tool_name == CASE_NOTE_ADD_TOOL).one()
        self.assertTrue(audit.allowed)
        self.assertEqual(audit.status, "SUCCESS")

        empty = self.client.post(
            f"/api/admin/cases/{self.case.id}/notes",
            headers=headers,
            json={"note": ""},
        )
        self.assertEqual(empty.status_code, 422)

    def test_admin_can_trigger_test_email_endpoint(self):
        with patch(
            "app.api.routes.ToolOrchestrationService.send_test_email",
            return_value={"status": "SUCCESS", "message": "ok", "recipients": ["admin@example.com"]},
        ):
            response = self.client.post(
                "/api/admin/alerts/test",
                headers=self.auth("admin-test", "admin-pass"),
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "SUCCESS")
        self.assertEqual(response.json()["recipients"], ["admin@example.com"])

    def test_student_cannot_trigger_test_email(self):
        response = self.client.post(
            "/api/admin/alerts/test",
            headers=self.auth("student-test", "student-pass"),
        )

        self.assertEqual(response.status_code, 403)

    def test_test_email_reports_log_mode(self):
        settings = Settings(
            _env_file=None,
            alert_email_delivery_mode="log",
            alert_email_to="admin@example.com",
            alert_email_from="from@example.com",
            smtp_host="127.0.0.1",
        )

        result = ToolOrchestrationService(None, settings).send_test_email()

        self.assertEqual(result["status"], "FAILED")
        self.assertIn("投递模式", result["message"])

    def test_test_email_reports_missing_smtp_config(self):
        settings = Settings(
            _env_file=None,
            alert_email_delivery_mode="smtp",
            alert_email_to="admin@example.com",
            alert_email_from="",
            smtp_host="",
            smtp_username="",
        )

        result = ToolOrchestrationService(None, settings).send_test_email()

        self.assertEqual(result["status"], "FAILED")
        self.assertIn("缺少邮件配置", result["message"])

    def test_test_email_reports_missing_password(self):
        settings = Settings(
            _env_file=None,
            alert_email_delivery_mode="smtp",
            alert_email_to="admin@example.com",
            alert_email_from="user@example.com",
            smtp_host="smtp.example.com",
            smtp_username="user@example.com",
            smtp_password="",
        )

        result = ToolOrchestrationService(None, settings).send_test_email()

        self.assertEqual(result["status"], "FAILED")
        self.assertIn("SMTP_PASSWORD", result["message"])


if __name__ == "__main__":
    unittest.main()
