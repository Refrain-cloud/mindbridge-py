import unittest
import uuid

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import Base
from app.core.enums import EmotionLabel, IntentType, RiskCaseStatus, RiskLevel, ToolJobKind, ToolJobStatus
from app.models.entities import (
    ChatSession,
    DeadLetterRecord,
    PsychologicalReport,
    RiskCase,
    ToolJob,
    UserAccount,
    now,
)
from app.services.tool_queue import ToolQueueService, ToolQueueWorker


class ToolQueueConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.settings = Settings(
            _env_file=None,
            database_url="sqlite:///:memory:",
            tool_queue_enabled=True,
            knowledge_vector_enabled=False,
            alert_dedup_window_minutes=30,
        )
        self.user = UserAccount(username="queue-student", display_name="Queue Student", password_hash="x")
        self.user.roles = {"ROLE_USER"}
        self.db.add(self.user)
        self.db.commit()
        self.session = ChatSession(public_id=uuid.uuid4().hex, user_id=self.user.id, title="queue")
        self.db.add(self.session)
        self.db.commit()
        self.db.refresh(self.session)

    def tearDown(self):
        self.db.close()

    def _worker(self) -> ToolQueueWorker:
        worker = ToolQueueWorker(self.settings, session_factory=sessionmaker(bind=self.engine))
        self.addCleanup(worker.excel_executor.shutdown, wait=False, cancel_futures=True)
        self.addCleanup(worker.email_executor.shutdown, wait=False, cancel_futures=True)
        return worker

    def _report(self, risk=RiskLevel.HIGH.value, content="高风险") -> PsychologicalReport:
        report = PsychologicalReport(
            user_id=self.user.id,
            session_id=self.session.id,
            content=content,
            intent=IntentType.RISK.value,
            emotion=EmotionLabel.HIGH_RISK.value,
            emotion_score=4.0,
            risk_level=risk,
            confidence=0.95,
            summary="queue test",
        )
        self.db.add(report)
        self.db.commit()
        self.db.refresh(report)
        return report

    def test_atomic_claim_does_not_double_claim(self):
        worker = self._worker()
        report = self._report()
        for index in range(2):
            self.db.add(
                ToolJob(
                    report_id=report.id,
                    kind=ToolJobKind.EXCEL_REPORT.value,
                    status=ToolJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=3,
                    run_after=now(),
                    last_error=f"job-{index}",
                )
            )
        self.db.commit()

        first = worker._claim_jobs(self.db, 2)
        second = worker._claim_jobs(self.db, 2)

        self.assertEqual(len(first), 2)
        self.assertEqual(second, [])

    def test_dependency_dead_letter_propagates_instead_of_waiting_forever(self):
        worker = self._worker()
        report = self._report()
        parent = ToolJob(
            report_id=report.id,
            kind=ToolJobKind.CASE_CREATE.value,
            status=ToolJobStatus.DEAD.value,
            attempts=3,
            max_attempts=3,
        )
        self.db.add(parent)
        self.db.commit()
        self.db.refresh(parent)
        child = ToolJob(
            report_id=report.id,
            kind=ToolJobKind.ALERT_SEND.value,
            status=ToolJobStatus.RUNNING.value,
            attempts=0,
            max_attempts=3,
            depends_on_job_id=parent.id,
        )
        self.db.add(child)
        self.db.commit()
        self.db.refresh(child)

        worker._run_job(child.id)

        self.db.refresh(child)
        self.assertEqual(child.status, ToolJobStatus.DEAD.value)
        dead_letter = self.db.query(DeadLetterRecord).filter(DeadLetterRecord.job_id == child.id).first()
        self.assertIsNotNone(dead_letter)

    def test_recent_alert_for_same_student_suppresses_new_alert_job(self):
        old_report = self._report(content="上一条高风险")
        self.db.add(
            RiskCase(
                report_id=old_report.id,
                risk_level=RiskLevel.HIGH.value,
                status=RiskCaseStatus.ALERT_SENT.value,
                owner="counselor",
                summary="old",
            )
        )
        self.db.commit()
        new_report = self._report(content="这一条高风险")

        jobs = ToolQueueService(self.db, self.settings).enqueue_report(new_report.id, RiskLevel.HIGH.value)

        kinds = {job.kind for job in jobs}
        self.assertEqual(kinds, {ToolJobKind.EXCEL_REPORT.value, ToolJobKind.CASE_CREATE.value})


if __name__ == "__main__":
    unittest.main()
