from app.core.bootstrap import create_schema
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.enums import ToolJobKind, ToolStatus
from app.models.entities import PsychologicalReport, RiskCase
from app.services.tool_governance import (
    ALERT_ACK_TOOL,
    CASE_NOTE_ADD_TOOL,
    ToolGovernanceService,
)
from app.services.tools import ToolOrchestrationService

try:
    from mcp.server.fastmcp import FastMCP
except Exception as exc:  # pragma: no cover
    raise RuntimeError("请先安装 requirements.txt 中的 mcp 依赖") from exc


mcp = FastMCP("mindbridge-python-tools")
_schema_ready = False


def _ensure_schema() -> None:
    global _schema_ready
    if not _schema_ready:
        create_schema()
        _schema_ready = True


def _run_governed(db, tool_name: str, report: PsychologicalReport, action) -> str:
    """Authorize, audit and execute one tool action through the shared policy registry."""
    governance = ToolGovernanceService(db)
    audit = governance.start_tool(tool_name, report, report.id)
    if not audit.allowed:
        return f"blocked: {audit.reason}"
    try:
        result = action()
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        governance.finish(audit, "FAILED", reason)
        return f"failed: {reason}"
    governance.finish(audit, "SUCCESS")
    return result


@mcp.tool()
def mindbridge_excel_report(report_id: int) -> str:
    """Write one psychological risk report into the MindBridge Excel ledger."""
    _ensure_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            return f"report {report_id} not found"

        def action() -> str:
            record = ToolOrchestrationService(db, get_settings()).write_excel(report)
            return f"success: {record.file_path}"

        return _run_governed(db, ToolJobKind.EXCEL_REPORT.value, report, action)
    finally:
        db.close()


@mcp.tool()
def mindbridge_case_create(report_id: int) -> str:
    """Create or return the active MindBridge risk case for one psychological report."""
    _ensure_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            return f"report {report_id} not found"

        def action() -> str:
            case = ToolOrchestrationService(db, get_settings()).create_case(report)
            return f"success: caseId={case.id}, reportId={case.report_id}, status={case.status}"

        return _run_governed(db, ToolJobKind.CASE_CREATE.value, report, action)
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_send(case_id: int) -> str:
    """Send or record the counselor alert for one MindBridge risk case."""
    _ensure_schema()
    db = SessionLocal()
    try:
        case = db.get(RiskCase, case_id)
        if case is None:
            return f"case {case_id} not found"
        report = db.get(PsychologicalReport, case.report_id)
        if report is None:
            return f"report {case.report_id} not found"

        def action() -> str:
            record = ToolOrchestrationService(db, get_settings()).send_case_alert(case)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return f"{record.status}: caseId={case_id}, {record.channel} -> {record.recipient}: {record.message}"

        return _run_governed(db, ToolJobKind.ALERT_SEND.value, report, action)
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_ack(case_id: int, actor: str, note: str = "") -> str:
    """Mark a MindBridge risk case as acknowledged by a counselor or administrator."""
    _ensure_schema()
    db = SessionLocal()
    try:
        case = db.get(RiskCase, case_id)
        if case is None:
            return f"case {case_id} not found"
        report = db.get(PsychologicalReport, case.report_id)
        if report is None:
            return f"report {case.report_id} not found"

        def action() -> str:
            updated = ToolOrchestrationService(db, get_settings()).acknowledge_case(case_id, actor, note)
            return f"success: caseId={updated.id}, status={updated.status}, acknowledgedBy={updated.acknowledged_by}"

        return _run_governed(db, ALERT_ACK_TOOL, report, action)
    finally:
        db.close()


@mcp.tool()
def mindbridge_case_note_add(case_id: int, actor: str, note: str) -> str:
    """Append a follow-up note to a MindBridge risk case."""
    _ensure_schema()
    db = SessionLocal()
    try:
        case = db.get(RiskCase, case_id)
        if case is None:
            return f"case {case_id} not found"
        report = db.get(PsychologicalReport, case.report_id)
        if report is None:
            return f"report {case.report_id} not found"

        def action() -> str:
            record = ToolOrchestrationService(db, get_settings()).add_case_note(case_id, actor, note)
            return f"success: noteId={record.id}, caseId={record.case_id}"

        return _run_governed(db, CASE_NOTE_ADD_TOOL, report, action)
    finally:
        db.close()


@mcp.tool()
def mindbridge_alert_notify(report_id: int) -> str:
    """Send a high-risk alert email and record the notification result for one psychological report."""
    _ensure_schema()
    db = SessionLocal()
    try:
        report = db.get(PsychologicalReport, report_id)
        if report is None:
            return f"report {report_id} not found"

        def action() -> str:
            record = ToolOrchestrationService(db, get_settings()).notify(report)
            if record.status != ToolStatus.SUCCESS.value:
                raise RuntimeError(record.message)
            return f"{record.status}: {record.channel} -> {record.recipient}: {record.message}"

        return _run_governed(db, ToolJobKind.RISK_ALERT.value, report, action)
    finally:
        db.close()


if __name__ == "__main__":
    mcp.run()
