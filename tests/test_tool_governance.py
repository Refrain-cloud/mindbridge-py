import unittest
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.core.enums import RiskLevel, ToolJobKind
from app.models.entities import ToolAuditRecord
from app.services.tool_governance import (
    ALERT_ACK_TOOL,
    CASE_NOTE_ADD_TOOL,
    ToolGovernanceService,
    ToolPolicyRegistry,
)


def report(risk: RiskLevel):
    return SimpleNamespace(risk_level=risk.value)


class ToolGovernanceTests(unittest.TestCase):
    def test_high_risk_alert_is_allowed_only_for_high_risk(self):
        allowed, _, _ = ToolPolicyRegistry.authorize(ToolJobKind.ALERT_SEND.value, report(RiskLevel.HIGH))
        blocked, reason, _ = ToolPolicyRegistry.authorize(ToolJobKind.ALERT_SEND.value, report(RiskLevel.LOW))

        self.assertTrue(allowed)
        self.assertFalse(blocked)
        self.assertIn("不允许", reason)

    def test_medium_case_create_is_allowed_but_low_is_blocked(self):
        allowed, _, _ = ToolPolicyRegistry.authorize(ToolJobKind.CASE_CREATE.value, report(RiskLevel.MEDIUM))
        blocked, _, _ = ToolPolicyRegistry.authorize(ToolJobKind.CASE_CREATE.value, report(RiskLevel.LOW))

        self.assertTrue(allowed)
        self.assertFalse(blocked)

    def test_unknown_tool_is_blocked(self):
        allowed, reason, policy = ToolPolicyRegistry.authorize("DELETE_EVERYTHING", report(RiskLevel.HIGH))

        self.assertFalse(allowed)
        self.assertIsNone(policy)
        self.assertIn("未知工具", reason)

    def test_ack_and_note_are_allowed_only_for_medium_or_high(self):
        for tool in (ALERT_ACK_TOOL, CASE_NOTE_ADD_TOOL):
            allowed, _, _ = ToolPolicyRegistry.authorize(tool, report(RiskLevel.MEDIUM))
            blocked, _, _ = ToolPolicyRegistry.authorize(tool, report(RiskLevel.LOW))

            self.assertTrue(allowed)
            self.assertFalse(blocked)


class ToolGovernanceAuditTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_authorized_tool_writes_authorized_audit_record(self):
        governed_report = SimpleNamespace(id=11, risk_level=RiskLevel.HIGH.value)

        record = ToolGovernanceService(self.db).start_tool(ToolJobKind.ALERT_SEND.value, governed_report)

        self.assertTrue(record.allowed)
        self.assertEqual(record.status, "AUTHORIZED")
        self.assertEqual(record.report_id, 11)
        self.assertEqual(self.db.query(ToolAuditRecord).count(), 1)

    def test_blocked_tool_writes_blocked_audit_record(self):
        governed_report = SimpleNamespace(id=12, risk_level=RiskLevel.LOW.value)

        record = ToolGovernanceService(self.db).start_tool(ToolJobKind.CASE_CREATE.value, governed_report)

        self.assertFalse(record.allowed)
        self.assertEqual(record.status, "BLOCKED")
        self.assertIn("不允许", record.reason)
        self.assertEqual(self.db.query(ToolAuditRecord).count(), 1)


if __name__ == "__main__":
    unittest.main()
