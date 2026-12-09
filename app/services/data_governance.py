from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import (
    AgentRunTrace,
    ChatMessage,
    ChatSession,
    DataAccessAudit,
    PsychologicalReport,
    RiskCase,
    UserAccount,
    now,
)
from app.services.memory import RedisShortTermMemoryStore


logger = logging.getLogger(__name__)


class DataGovernanceService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings

    def audit_access(
        self,
        actor: UserAccount | None,
        action: str,
        resource_type: str,
        resource_id: str = "",
        detail: str = "",
    ) -> None:
        if not getattr(self.settings, "admin_read_audit_enabled", True):
            return
        record = DataAccessAudit(
            actor_username=actor.username if actor else "system",
            actor_role=",".join(actor.roles) if actor else "system",
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id),
            detail=detail,
        )
        self.db.add(record)
        self.db.commit()

    def purge_expired(self) -> dict[str, int]:
        """Delete trace/history data past the configured retention window."""
        deleted: dict[str, int] = {}
        trace_days = int(getattr(self.settings, "agent_trace_retention_days", 90))
        if trace_days > 0:
            cutoff = now() - timedelta(days=trace_days)
            count = (
                self.db.query(AgentRunTrace)
                .filter(AgentRunTrace.created_at < cutoff)
                .delete(synchronize_session=False)
            )
            deleted["agentRunTraces"] = int(count)

        history_days = int(getattr(self.settings, "chat_history_retention_days", 0))
        if history_days > 0:
            cutoff = now() - timedelta(days=history_days)
            count = self.db.query(ChatMessage).filter(ChatMessage.created_at < cutoff).delete(synchronize_session=False)
            deleted["chatMessages"] = int(count)
        self.db.commit()
        return deleted

    def erase_student_data(self, user: UserAccount) -> dict[str, int]:
        """Fulfil a student erasure request while retaining a redacted risk ledger."""
        report_rows = self.db.query(PsychologicalReport).filter(PsychologicalReport.user_id == user.id).all()
        report_ids = [report.id for report in report_rows]
        for report in report_rows:
            report.content = "[已按学生请求删除]"
            report.summary = "[已按学生请求删除]"
            self.db.add(report)

        cases = (
            self.db.query(RiskCase).filter(RiskCase.report_id.in_(report_ids)).all()
            if report_ids
            else []
        )
        for case in cases:
            case.summary = "[已按学生请求删除]"
            case.handoff_summary = "[已按学生请求删除]"
            self.db.add(case)

        traces = self.db.query(AgentRunTrace).filter(AgentRunTrace.user_id == user.id).all()
        for trace in traces:
            trace.original_input = "[已按学生请求删除]"
            trace.sanitized_input = "[已按学生请求删除]"
            trace.memory_brief = ""
            trace.agent_steps_json = "[]"
            trace.response_messages_json = "[]"
            trace.assessment_json = "{}"
            self.db.add(trace)

        sessions = self.db.query(ChatSession).filter(ChatSession.user_id == user.id).all()
        session_public_ids = [session.public_id for session in sessions]
        session_ids = [session.id for session in sessions]
        message_count = (
            self.db.query(ChatMessage).filter(ChatMessage.session_id.in_(session_ids)).count()
            if session_ids
            else 0
        )
        if session_ids:
            self.db.query(ChatMessage).filter(ChatMessage.session_id.in_(session_ids)).delete(
                synchronize_session=False
            )
        # Keep empty session shells: reports reference session ids and the risk
        # ledger must remain referentially intact. Titles are redacted too.
        for session in sessions:
            session.title = "[已删除]"
            self.db.add(session)
        self.db.commit()
        self._delete_redis_keys(user.id, session_public_ids)

        self.audit_access(
            user,
            "ERASE",
            "student",
            str(user.id),
            f"sessions={len(sessions)}, messages={message_count}, reports={len(report_rows)}",
        )
        return {
            "sessions": len(sessions),
            "messages": message_count,
            "reports": len(report_rows),
            "cases": len(cases),
            "traces": len(traces),
        }

    def _delete_redis_keys(self, user_id: int, session_public_ids: list[str]) -> None:
        if not session_public_ids:
            return
        try:
            store = RedisShortTermMemoryStore(self.settings)
            client = store.client
            if client is None:
                return
            keys = [f"mindbridge:short-term-memory:{public_id}" for public_id in session_public_ids]
            for agent in ("UnderstandingAgent", "SafetyAgent", "ContextAgent", "ResponseAgent", "CoordinatorAgent"):
                keys.extend(f"agent:{agent}:{public_id}" for public_id in session_public_ids)
            client.delete(*keys)
        except Exception as exc:  # noqa: BLE001 - erasure must not fail because cache is down
            logger.warning("Failed to clear Redis memory for user=%s: %s", user_id, exc)
