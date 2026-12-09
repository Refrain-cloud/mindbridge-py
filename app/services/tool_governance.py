
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.core.enums import RiskLevel, ToolJobKind
from app.models.entities import PsychologicalReport, ToolAuditRecord, ToolJob


ALERT_ACK_TOOL = "ALERT_ACK"
CASE_NOTE_ADD_TOOL = "CASE_NOTE_ADD"


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    description: str
    allowed_risks: tuple[str, ...]
    requires_report: bool = True


class ToolPolicyRegistry:
    POLICIES: dict[str, ToolPolicy] = {
        ToolJobKind.EXCEL_REPORT.value: ToolPolicy(
            name=ToolJobKind.EXCEL_REPORT.value,
            description="Write a psychological report row into the counselor-facing Excel ledger.",
            allowed_risks=(RiskLevel.LOW.value, RiskLevel.MEDIUM.value, RiskLevel.HIGH.value),
        ),
        ToolJobKind.CASE_CREATE.value: ToolPolicy(
            name=ToolJobKind.CASE_CREATE.value,
            description="Create or reuse a counselor-facing risk case for medium/high risk reports.",
            allowed_risks=(RiskLevel.MEDIUM.value, RiskLevel.HIGH.value),
        ),
        ToolJobKind.ALERT_SEND.value: ToolPolicy(
            name=ToolJobKind.ALERT_SEND.value,
            description="Send or log an urgent counselor alert for high risk reports.",
            allowed_risks=(RiskLevel.HIGH.value,),
        ),
        ToolJobKind.RISK_ALERT.value: ToolPolicy(
            name=ToolJobKind.RISK_ALERT.value,
            description="Legacy high-risk alert action; retained for compatibility.",
            allowed_risks=(RiskLevel.HIGH.value,),
        ),
        ALERT_ACK_TOOL: ToolPolicy(
            name=ALERT_ACK_TOOL,
            description="Acknowledge an existing medium/high risk case.",
            allowed_risks=(RiskLevel.MEDIUM.value, RiskLevel.HIGH.value),
        ),
        CASE_NOTE_ADD_TOOL: ToolPolicy(
            name=CASE_NOTE_ADD_TOOL,
            description="Append a follow-up note to an existing medium/high risk case.",
            allowed_risks=(RiskLevel.MEDIUM.value, RiskLevel.HIGH.value),
        ),
    }

    @classmethod
    def policy_for(cls, tool_name: str) -> ToolPolicy | None:
        return cls.POLICIES.get(tool_name)

    @classmethod
    def authorize(cls, tool_name: str, report: PsychologicalReport | None) -> tuple[bool, str, ToolPolicy | None]:
        policy = cls.policy_for(tool_name)
        if policy is None:
            return False, f"未知工具：{tool_name}", None
        if policy.requires_report and report is None:
            return False, "工具执行需要心理报告，但未找到 report", policy
        risk = report.risk_level if report is not None else ""
        if risk not in policy.allowed_risks:
            return False, f"工具 {tool_name} 不允许处理风险等级 {risk}", policy
        return True, "允许执行", policy


class ToolGovernanceService:
    def __init__(self, db: Session):
        self.db = db

    def start_job(self, job: ToolJob, report: PsychologicalReport | None) -> ToolAuditRecord:
        return self._start(
            tool_name=job.kind,
            job_id=job.id,
            report_id=job.report_id,
            report=report,
            payload={"jobId": job.id, "kind": job.kind, "attempts": job.attempts},
        )

    def start_tool(
        self,
        tool_name: str,
        report: PsychologicalReport | None,
        report_id: int | None = None,
    ) -> ToolAuditRecord:
        """Record an authorization decision for a direct MCP tool invocation."""
        resolved_report_id = report_id if report_id is not None else (report.id if report is not None else None)
        return self._start(
            tool_name=tool_name,
            job_id=None,
            report_id=resolved_report_id,
            report=report,
            payload={"tool": tool_name},
        )

    def _start(
        self,
        tool_name: str,
        job_id: int | None,
        report_id: int | None,
        report: PsychologicalReport | None,
        payload: dict[str, Any],
    ) -> ToolAuditRecord:
        allowed, reason, policy = ToolPolicyRegistry.authorize(tool_name, report)
        record = ToolAuditRecord(
            job_id=job_id,
            report_id=report_id,
            tool_name=tool_name,
            policy=policy.name if policy else "unknown",
            allowed=allowed,
            status="AUTHORIZED" if allowed else "BLOCKED",
            reason=reason,
            payload=_json(
                {
                    **payload,
                    "riskLevel": report.risk_level if report is not None else None,
                    "policy": asdict(policy) if policy else None,
                }
            ),
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def require_allowed(self, job: ToolJob, report: PsychologicalReport | None) -> None:
        self.require_tool_allowed(job.kind, report)

    def require_tool_allowed(self, tool_name: str, report: PsychologicalReport | None) -> None:
        allowed, reason, _ = ToolPolicyRegistry.authorize(tool_name, report)
        if not allowed:
            raise RuntimeError(reason)

    def finish(self, record: ToolAuditRecord, status: str, reason: str = "", payload: dict[str, Any] | None = None) -> ToolAuditRecord:
        record.status = status
        record.reason = reason or record.reason
        if payload is not None:
            record.payload = _json(payload)
        record.updated_at = utcnow()
        self.db.add(record)
        self.db.commit()
        return record


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
