from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.enums import RiskCaseStatus, RiskLevel, ToolJobKind, ToolJobStatus, ToolStatus
from app.models.entities import AlertRecord, DeadLetterRecord, ExcelRecord, PsychologicalReport, RiskCase, ToolJob
from app.services.tool_governance import ToolGovernanceService
from app.services.tools import ToolOrchestrationService


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


logger = logging.getLogger(__name__)


class ToolQueueService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings

    def enqueue_report(self, report_id: int, risk_level: str | None) -> list[ToolJob]:
        report = self.db.get(PsychologicalReport, report_id)
        excel_job = self._find_or_create(ToolJobKind.EXCEL_REPORT.value, report_id)
        jobs = [excel_job]
        case_job = None
        if risk_level in {RiskLevel.MEDIUM.value, RiskLevel.HIGH.value}:
            case_job = self._find_or_create(ToolJobKind.CASE_CREATE.value, report_id)
            jobs.append(case_job)
        if risk_level == RiskLevel.HIGH.value:
            if report is not None and self._recent_alert_for_student(report):
                # Suppress alert storms: the student already has an active alert
                # from a recent high-risk report. The new report still creates a
                # case and Excel row for the counselor.
                self.db.commit()
                return jobs
            alert_job = self._find_or_create(ToolJobKind.ALERT_SEND.value, report_id, case_job.id if case_job else None)
            jobs.append(alert_job)
        self.db.commit()
        return jobs

    def _recent_alert_for_student(self, report: PsychologicalReport) -> bool:
        window_minutes = int(getattr(self.settings, "alert_dedup_window_minutes", 0))
        if window_minutes <= 0:
            return False
        cutoff = utcnow() - timedelta(minutes=window_minutes)
        return (
            self.db.query(RiskCase.id)
            .join(PsychologicalReport, RiskCase.report_id == PsychologicalReport.id)
            .filter(
                PsychologicalReport.user_id == report.user_id,
                RiskCase.report_id != report.id,
                RiskCase.status.in_([RiskCaseStatus.ALERT_SENT.value, RiskCaseStatus.ACKNOWLEDGED.value]),
                RiskCase.updated_at >= cutoff,
            )
            .first()
            is not None
        )

    def _find_or_create(self, kind: str, report_id: int, depends_on_job_id: int | None = None) -> ToolJob:
        existing = (
            self.db.query(ToolJob)
            .filter(ToolJob.report_id == report_id, ToolJob.kind == kind)
            .filter(ToolJob.status.in_([ToolJobStatus.PENDING.value, ToolJobStatus.RUNNING.value, ToolJobStatus.SUCCESS.value]))
            .first()
        )
        if existing is not None:
            return existing
        job = ToolJob(
            report_id=report_id,
            kind=kind,
            status=ToolJobStatus.PENDING.value,
            attempts=0,
            max_attempts=self.settings.tool_queue_max_attempts,
            depends_on_job_id=depends_on_job_id,
            run_after=utcnow(),
            last_error="",
        )
        self.db.add(job)
        self.db.flush()
        return job


class RateLimiter:
    def __init__(self, limit_per_minute: int):
        self.limit = max(0, limit_per_minute)
        self.events: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self) -> tuple[bool, float]:
        if self.limit <= 0:
            return True, 0.0
        now_ts = time.monotonic()
        with self.lock:
            while self.events and now_ts - self.events[0] >= 60.0:
                self.events.popleft()
            if len(self.events) < self.limit:
                self.events.append(now_ts)
                return True, 0.0
            retry_after = max(1.0, 60.0 - (now_ts - self.events[0]))
            return False, retry_after


class ToolQueueWorker:
    def __init__(self, settings: Settings, session_factory=None):
        self.settings = settings
        self.session_factory = session_factory or SessionLocal
        self.stop_event = threading.Event()
        self.dispatcher: threading.Thread | None = None
        self.excel_executor = ThreadPoolExecutor(
            max_workers=max(1, settings.tool_queue_excel_workers),
            thread_name_prefix="mindbridge-excel",
        )
        self.email_executor = ThreadPoolExecutor(
            max_workers=max(1, settings.tool_queue_email_workers),
            thread_name_prefix="mindbridge-email",
        )
        self.email_limiter = RateLimiter(settings.alert_email_rate_limit_per_minute)

    def start(self) -> None:
        if not self.settings.tool_queue_enabled or self.dispatcher is not None:
            return
        self._recover_running_jobs()
        self.dispatcher = threading.Thread(target=self._loop, name="mindbridge-tool-dispatcher", daemon=True)
        self.dispatcher.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.dispatcher is not None:
            self.dispatcher.join(timeout=5)
        self.excel_executor.shutdown(wait=False, cancel_futures=True)
        self.email_executor.shutdown(wait=False, cancel_futures=True)
        self._requeue_running_jobs()

    def _requeue_running_jobs(self) -> None:
        """Return interrupted RUNNING jobs to PENDING so the next start can retry them."""
        db = self.session_factory()
        try:
            db.query(ToolJob).filter(ToolJob.status == ToolJobStatus.RUNNING.value).update(
                {
                    ToolJob.status: ToolJobStatus.PENDING.value,
                    ToolJob.last_error: "服务停止时恢复未完成任务",
                    ToolJob.run_after: utcnow(),
                    ToolJob.updated_at: utcnow(),
                },
                synchronize_session=False,
            )
            db.commit()
        except Exception:
            logger.exception("Failed to requeue running tool jobs on shutdown")
        finally:
            db.close()

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._dispatch_once()
            except Exception:
                logger.exception("Tool queue dispatch failed")
            self.stop_event.wait(self.settings.tool_queue_poll_interval_seconds)

    def _dispatch_once(self) -> None:
        db = self.session_factory()
        try:
            claimed = self._claim_jobs(db, int(self.settings.tool_queue_batch_size))
            for job in claimed:
                executor = self._executor_for(job)
                executor.submit(self._run_job, job.id)
        finally:
            db.close()

    def _claim_jobs(self, db: Session, batch_size: int) -> list[ToolJob]:
        """Claim jobs with compare-and-set updates so multiple workers cannot double-run one job."""
        now = utcnow()
        candidate_ids = [
            row[0]
            for row in (
                db.query(ToolJob.id)
                .filter(ToolJob.status == ToolJobStatus.PENDING.value, ToolJob.run_after <= now)
                .order_by(ToolJob.created_at.asc())
                .limit(max(batch_size * 3, batch_size))
                .all()
            )
        ]
        claimed: list[ToolJob] = []
        for job_id in candidate_ids:
            result = db.execute(
                update(ToolJob)
                .where(ToolJob.id == job_id, ToolJob.status == ToolJobStatus.PENDING.value)
                .values(status=ToolJobStatus.RUNNING.value, updated_at=now)
            )
            db.commit()
            if result.rowcount == 1:
                job = db.get(ToolJob, job_id)
                if job is not None:
                    claimed.append(job)
            if len(claimed) >= batch_size:
                break
        return claimed

    def _executor_for(self, job: ToolJob) -> ThreadPoolExecutor:
        if job.kind in {ToolJobKind.EXCEL_REPORT.value, ToolJobKind.CASE_CREATE.value}:
            return self.excel_executor
        return self.email_executor

    def _run_job(self, job_id: int) -> None:
        db = self.session_factory()
        try:
            job = db.get(ToolJob, job_id)
            if job is None or job.status != ToolJobStatus.RUNNING.value:
                return
            dependency = self._dependency_status(db, job)
            if dependency == "FAILED":
                self._dead_letter_dependency(db, job)
                return
            if dependency == "WAITING":
                self._requeue(db, job, self._dependency_wait_reason(job), 2.0)
                return
            if job.kind in {ToolJobKind.RISK_ALERT.value, ToolJobKind.ALERT_SEND.value}:
                allowed, retry_after = self._rate_limit_allow(db)
                if not allowed:
                    self._requeue(db, job, "邮件预警限流中，稍后重试", retry_after)
                    return
            report = db.get(PsychologicalReport, job.report_id)
            governance = ToolGovernanceService(db)
            audit = governance.start_job(job, report)
            if not audit.allowed:
                self._block_job(db, job, audit.reason)
                return
            job.attempts += 1
            job.updated_at = utcnow()
            db.add(job)
            db.commit()
            try:
                self._execute(db, job, report)
            except Exception as exc:
                governance.finish(audit, "FAILED", f"{type(exc).__name__}: {exc}")
                raise
            governance.finish(audit, "SUCCESS")
            job.status = ToolJobStatus.SUCCESS.value
            job.last_error = ""
            job.updated_at = utcnow()
            db.add(job)
            db.commit()
        except Exception as exc:
            try:
                self._fail_or_dead_letter(db, job_id, exc)
            except Exception:
                logger.exception("Failed to record tool job failure")
        finally:
            db.close()

    def _block_job(self, db: Session, job: ToolJob, reason: str) -> None:
        """Terminal state for jobs rejected by policy; never retried."""
        message = f"策略拒绝：{reason}"
        job.status = ToolJobStatus.BLOCKED.value
        job.last_error = message
        job.updated_at = utcnow()
        db.add(job)
        db.add(
            DeadLetterRecord(
                job_id=job.id,
                report_id=job.report_id,
                kind=job.kind,
                reason=message,
                payload=json.dumps(
                    {"reportId": job.report_id, "kind": job.kind, "attempts": job.attempts},
                    ensure_ascii=False,
                ),
            )
        )
        db.commit()

    def _execute(self, db: Session, job: ToolJob, report: PsychologicalReport) -> None:
        if report is None:
            raise RuntimeError(f"report {job.report_id} not found")
        tools = ToolOrchestrationService(db, self.settings)
        if job.kind == ToolJobKind.EXCEL_REPORT.value:
            record = tools.write_excel(report)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        if job.kind == ToolJobKind.CASE_CREATE.value:
            tools.create_case(report)
            return
        if job.kind == ToolJobKind.ALERT_SEND.value:
            case = tools.create_case(report)
            record = tools.send_case_alert(case)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        if job.kind == ToolJobKind.RISK_ALERT.value:
            record = tools.notify(report)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return
        raise RuntimeError(f"unknown tool job kind: {job.kind}")

    def _dependency_status(self, db: Session, job: ToolJob) -> str:
        if job.kind not in {ToolJobKind.RISK_ALERT.value, ToolJobKind.ALERT_SEND.value}:
            return "READY"
        if job.depends_on_job_id:
            dependency = db.get(ToolJob, job.depends_on_job_id)
            if dependency is None:
                return "FAILED"
            if dependency.status == ToolJobStatus.SUCCESS.value:
                return "READY"
            if dependency.status in {ToolJobStatus.DEAD.value, ToolJobStatus.BLOCKED.value}:
                return "FAILED"
            return "WAITING"
        if job.kind == ToolJobKind.ALERT_SEND.value:
            ready = db.query(RiskCase).filter(RiskCase.report_id == job.report_id).first() is not None
        else:
            ready = (
                db.query(ExcelRecord)
                .filter(ExcelRecord.report_id == job.report_id, ExcelRecord.status == ToolStatus.SUCCESS.value)
                .first()
                is not None
            )
        if ready:
            return "READY"
        timeout = float(getattr(self.settings, "tool_queue_dependency_timeout_seconds", 3600))
        if timeout > 0 and utcnow() - job.created_at > timedelta(seconds=timeout):
            return "FAILED"
        return "WAITING"

    def _dependency_ready(self, db: Session, job: ToolJob) -> bool:
        return self._dependency_status(db, job) == "READY"

    def _dead_letter_dependency(self, db: Session, job: ToolJob) -> None:
        message = f"依赖任务未成功完成：{self._dependency_wait_reason(job)}"
        job.status = ToolJobStatus.DEAD.value
        job.last_error = message
        job.updated_at = utcnow()
        db.add(job)
        db.add(
            DeadLetterRecord(
                job_id=job.id,
                report_id=job.report_id,
                kind=job.kind,
                reason=message,
                payload=json.dumps(
                    {"reportId": job.report_id, "kind": job.kind, "dependsOn": job.depends_on_job_id},
                    ensure_ascii=False,
                ),
            )
        )
        db.commit()

    def _rate_limit_allow(self, db: Session) -> tuple[bool, float]:
        limit = int(getattr(self.settings, "alert_email_rate_limit_per_minute", 0))
        if limit <= 0:
            return True, 0.0
        cutoff = utcnow() - timedelta(minutes=1)
        recent = (
            db.query(AlertRecord)
            .filter(AlertRecord.channel == "email", AlertRecord.created_at >= cutoff)
            .count()
        )
        if recent >= limit:
            return False, 60.0
        allowed, retry_after = self.email_limiter.allow()
        return allowed, retry_after

    def _dependency_wait_reason(self, job: ToolJob) -> str:
        if job.kind == ToolJobKind.ALERT_SEND.value:
            return "等待风险个案创建成功后再发送预警"
        return "等待 Excel 台账写入成功后再发送预警"

    def _requeue(self, db: Session, job: ToolJob, reason: str, delay_seconds: float) -> None:
        job.status = ToolJobStatus.PENDING.value
        job.last_error = reason
        job.run_after = utcnow() + timedelta(seconds=max(1.0, delay_seconds))
        job.updated_at = utcnow()
        db.add(job)
        db.commit()

    def _fail_or_dead_letter(self, db: Session, job_id: int, exc: Exception) -> None:
        job = db.get(ToolJob, job_id)
        if job is None:
            return
        message = f"{type(exc).__name__}: {exc}"
        job.last_error = message
        job.updated_at = utcnow()
        if job.attempts >= job.max_attempts:
            job.status = ToolJobStatus.DEAD.value
            db.add(
                DeadLetterRecord(
                    job_id=job.id,
                    report_id=job.report_id,
                    kind=job.kind,
                    reason=message,
                    payload=json.dumps(
                        {"reportId": job.report_id, "kind": job.kind, "attempts": job.attempts},
                        ensure_ascii=False,
                    ),
                )
            )
        else:
            job.status = ToolJobStatus.PENDING.value
            job.run_after = utcnow() + timedelta(seconds=self.settings.tool_queue_retry_delay_seconds * max(1, job.attempts))
        db.add(job)
        db.commit()

    def _recover_running_jobs(self) -> None:
        db = self.session_factory()
        try:
            rows = db.query(ToolJob).filter(ToolJob.status == ToolJobStatus.RUNNING.value).all()
            for job in rows:
                job.status = ToolJobStatus.PENDING.value
                job.last_error = "服务重启后恢复未完成任务"
                job.run_after = utcnow()
                job.updated_at = utcnow()
                db.add(job)
            db.commit()
        finally:
            db.close()


_worker: ToolQueueWorker | None = None


def get_tool_queue_worker(settings: Settings) -> ToolQueueWorker:
    global _worker
    if _worker is None:
        _worker = ToolQueueWorker(settings)
    return _worker
