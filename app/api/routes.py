from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agents.factory import agent_framework_status
from app.agents.event_driven_runtime import EventDrivenAgentRuntimeService
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import current_user, require_admin
from app.models.entities import ChatSession, DataAccessAudit, PsychologicalReport, RiskCase, UserAccount
from app.schemas.dtos import (
    CaseAckRequest,
    CaseActionResponse,
    CaseNoteRequest,
    ChatRequest,
    EmailTestResponse,
    KnowledgeIngestRequest,
    KnowledgeIngestResponse,
    authority,
)
from app.services.chat import ChatService
from app.services.data_governance import DataGovernanceService
from app.services.knowledge import KnowledgeService
from app.services.model_assets import finetuned_model_status
from app.services.report import ReportService
from app.services.skills import MindBridgeSkillLibrary
from app.services.tool_governance import ALERT_ACK_TOOL, CASE_NOTE_ADD_TOOL, ToolGovernanceService
from app.services.tools import ToolOrchestrationService

router = APIRouter()


@router.get("/actuator/health")
def health():
    return {"status": "UP"}


@router.get("/actuator/health/readiness")
def readiness(db: Annotated[Session, Depends(get_db)]):
    settings = get_settings()
    checks: dict[str, str] = {}
    healthy = True
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "UP"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"DOWN: {type(exc).__name__}"
        healthy = False

    try:
        from app.services.memory import RedisShortTermMemoryStore

        client = RedisShortTermMemoryStore(settings).client
        checks["redis"] = "UP" if client is not None else "DEGRADED"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"DEGRADED: {type(exc).__name__}"

    try:
        from app.services.vector_store import ChromaKnowledgeStore

        store = ChromaKnowledgeStore(settings)
        if store.can_embed:
            store.count()
            checks["chroma"] = "UP"
        else:
            checks["chroma"] = "DEGRADED"
    except Exception as exc:  # noqa: BLE001
        checks["chroma"] = f"DOWN: {type(exc).__name__}"
        if settings.knowledge_vector_required:
            healthy = False

    if settings.ai_provider.lower() == "ollama":
        try:
            import httpx

            response = httpx.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=2.0)
            checks["llm"] = "UP" if response.status_code == 200 else f"DEGRADED: HTTP {response.status_code}"
        except Exception as exc:  # noqa: BLE001
            checks["llm"] = f"DEGRADED: {type(exc).__name__}"
    else:
        checks["llm"] = f"CONFIGURED: {settings.ai_provider}"

    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "UP" if healthy else "DOWN", "checks": checks},
    )


@router.get("/metrics", response_class=PlainTextResponse)
def metrics():
    from app.core.metrics import render_prometheus

    return PlainTextResponse(render_prometheus(), media_type="text/plain; version=0.0.4")


@router.get("/api/profile")
def profile(user: Annotated[UserAccount, Depends(current_user)]):
    return {
        "id": user.id,
        "username": user.username,
        "displayName": user.display_name,
        "roles": [authority(role) for role in user.roles],
    }


@router.post("/api/chat/stream")
async def chat_stream(
    request: ChatRequest,
    user: Annotated[UserAccount, Depends(current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    if "ROLE_ADMIN" in user.roles:
        raise HTTPException(403, "管理员账号只能查看后台记录，不能发起学生对话。")
    if request.sessionId:
        session = (
            db.query(ChatSession.id)
            .filter(ChatSession.public_id == request.sessionId, ChatSession.user_id == user.id)
            .first()
        )
        if session is None:
            raise HTTPException(404, "Session not found")
    service = ChatService(db, get_settings())
    return StreamingResponse(
        service.stream_chat(user, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/chat/sessions")
def chat_sessions(
    user: Annotated[UserAccount, Depends(current_user)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    if "ROLE_ADMIN" in user.roles:
        raise HTTPException(403, "管理员账号不能访问学生会话列表。")
    return ReportService(db).student_sessions(user.id, limit=max(1, min(limit, 200)), offset=max(0, offset))


@router.get("/api/chat/sessions/{session_id}")
def chat_conversation(
    session_id: str,
    user: Annotated[UserAccount, Depends(current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    if "ROLE_ADMIN" in user.roles:
        raise HTTPException(403, "管理员账号不能通过学生接口读取会话。")
    try:
        return ReportService(db).student_conversation(session_id, user.id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/api/agent/status")
def agent_status(user: Annotated[UserAccount, Depends(current_user)]):
    settings = get_settings()
    provider = settings.ai_provider.lower()
    model = settings.ollama_model if provider == "ollama" else settings.openai_model if provider == "openai" else "mock"
    framework = agent_framework_status(settings)
    return {
        "provider": provider,
        "model": model,
        "realModelEnabled": provider in {"ollama", "openai"},
        "agentFramework": framework,
        "finetunedModel": finetuned_model_status(settings),
        "agents": [
            {"name": "CoordinatorAgent", "status": "READY", "description": "维护任务板、预算、安全门槛、冲突仲裁和最终采纳"},
            {"name": "UnderstandingAgent", "status": "READY", "description": "独立理解用户输入，发布 intent artifact"},
            {"name": "SafetyAgent", "status": "READY", "description": "独立风险评估、SAFETY_OVERRIDE 和候选回复安全审查"},
            {"name": "ContextAgent", "status": "READY", "description": "独立记忆视图、RAG 检索和 skill 上下文聚合"},
            {"name": "ResponseAgent", "status": "READY", "description": "根据黑板 artifact 发布候选回复方案"},
        ],
        "skills": MindBridgeSkillLibrary.status_items(),
        "runtimeHarness": {
            "name": "MindBridgeAgentHarness",
            "status": "READY",
            "description": "统一管理单轮 Agent run 的输入脱敏、上下文注入、风险报告、工具计划和 trace 输出",
        },
        "loop": {
            "type": "event-driven-multi-agent",
            "maxSteps": EventDrivenAgentRuntimeService.max_steps,
            "scheduler": "claim-based-actor-runtime",
        },
        "collaboration": {
            "scheduler": "claim-based",
            "state": "append-only-blackboard",
            "messageBus": "per-agent inbox over shared mailbox",
            "fixedWorkflow": False,
            "agentIsolation": {
                "prompt": "per-agent system prompt",
                "memory": "per-agent private Redis key",
                "model": "per-agent model profile",
                "tools": "per-agent tool permissions",
            },
        },
    }


@router.get("/api/reports/me")
def my_reports(
    user: Annotated[UserAccount, Depends(current_user)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).latest_reports(user.id, limit=max(1, min(limit, 200)), offset=max(0, offset))


@router.get("/api/admin/reports")
def admin_reports(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).latest_reports(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/excel-records")
def admin_excel(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).excel_records(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/alerts")
def admin_alerts(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).alert_records(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/cases")
def admin_cases(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).risk_cases(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/cases/{case_id}/notes")
def admin_case_notes(case_id: int, _: Annotated[UserAccount, Depends(require_admin)], db: Annotated[Session, Depends(get_db)]):
    return ReportService(db).case_notes(case_id)


def _case_and_report(db: Session, case_id: int) -> tuple[RiskCase, PsychologicalReport]:
    case = db.get(RiskCase, case_id)
    if case is None:
        raise HTTPException(404, f"case {case_id} not found")
    report = db.get(PsychologicalReport, case.report_id)
    if report is None:
        raise HTTPException(404, f"report {case.report_id} not found")
    return case, report


def _run_case_action(db: Session, tool_name: str, report: PsychologicalReport, action):
    governance = ToolGovernanceService(db)
    audit = governance.start_tool(tool_name, report, report.id)
    if not audit.allowed:
        raise HTTPException(403, audit.reason)
    try:
        result = action()
    except Exception as exc:
        governance.finish(audit, "FAILED", f"{type(exc).__name__}: {exc}")
        if isinstance(exc, RuntimeError):
            raise HTTPException(400, str(exc)) from exc
        raise
    governance.finish(audit, "SUCCESS")
    return result


@router.post("/api/admin/cases/{case_id}/acknowledge", response_model=CaseActionResponse)
def admin_acknowledge_case(
    case_id: int,
    request: CaseAckRequest,
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    _, report = _case_and_report(db, case_id)
    actor = user.display_name or user.username
    _run_case_action(
        db,
        ALERT_ACK_TOOL,
        report,
        lambda: ToolOrchestrationService(db, get_settings()).acknowledge_case(case_id, actor, request.note),
    )
    service = ReportService(db)
    case = service.risk_case(case_id)
    if case is None:
        raise HTTPException(500, "case disappeared after acknowledge")
    return CaseActionResponse(case=case, notes=service.case_notes(case_id))


@router.post("/api/admin/cases/{case_id}/notes", response_model=CaseActionResponse)
def admin_add_case_note(
    case_id: int,
    request: CaseNoteRequest,
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    _, report = _case_and_report(db, case_id)
    actor = user.display_name or user.username
    _run_case_action(
        db,
        CASE_NOTE_ADD_TOOL,
        report,
        lambda: ToolOrchestrationService(db, get_settings()).add_case_note(case_id, actor, request.note),
    )
    service = ReportService(db)
    case = service.risk_case(case_id)
    if case is None:
        raise HTTPException(500, "case disappeared after note")
    return CaseActionResponse(case=case, notes=service.case_notes(case_id))


@router.post("/api/admin/alerts/test", response_model=EmailTestResponse)
def admin_test_email(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    result = ToolOrchestrationService(db, get_settings()).send_test_email()
    return EmailTestResponse(**result)


@router.get("/api/admin/tool-jobs")
def admin_tool_jobs(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).tool_jobs(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/dead-letters")
def admin_dead_letters(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).dead_letters(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/agent-traces")
def admin_agent_traces(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).agent_run_traces(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/tool-audits")
def admin_tool_audits(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 100,
    offset: int = 0,
):
    return ReportService(db).tool_audits(limit=max(1, min(limit, 500)), offset=max(0, offset))


@router.get("/api/admin/conversations/{session_id}")
def admin_conversation(
    session_id: str,
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    try:
        conversation = ReportService(db).conversation(session_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    DataGovernanceService(db, get_settings()).audit_access(
        user, "READ", "conversation", session_id, f"messages={len(conversation.messages)}"
    )
    return conversation


@router.delete("/api/profile/data")
def erase_my_data(
    user: Annotated[UserAccount, Depends(current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    result = DataGovernanceService(db, get_settings()).erase_student_data(user)
    return {"status": "DELETED", **result}


@router.post("/api/admin/maintenance/purge")
def purge_expired_data(
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    result = DataGovernanceService(db, get_settings()).purge_expired()
    DataGovernanceService(db, get_settings()).audit_access(user, "PURGE", "system", "retention", str(result))
    return {"status": "OK", "deleted": result}


@router.get("/api/admin/data-audits")
def admin_data_audits(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    rows = db.query(DataAccessAudit).order_by(DataAccessAudit.created_at.desc()).limit(200).all()
    return [
        {
            "id": row.id,
            "actorUsername": row.actor_username,
            "actorRole": row.actor_role,
            "action": row.action,
            "resourceType": row.resource_type,
            "resourceId": row.resource_id,
            "detail": row.detail,
            "createdAt": row.created_at,
        }
        for row in rows
    ]


@router.post("/api/admin/knowledge")
def ingest_knowledge(
    request: KnowledgeIngestRequest,
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
):
    try:
        chunks = KnowledgeService(db, get_settings()).ingest(request.source, request.content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return KnowledgeIngestResponse(source=request.source, chunks=chunks)


@router.get("/api/admin/knowledge/status")
def knowledge_status(_: Annotated[UserAccount, Depends(require_admin)], db: Annotated[Session, Depends(get_db)]):
    return KnowledgeService(db, get_settings()).status()


@router.post("/api/admin/knowledge/rebuild-vector")
def rebuild_knowledge_vector(_: Annotated[UserAccount, Depends(require_admin)], db: Annotated[Session, Depends(get_db)]):
    try:
        indexed = KnowledgeService(db, get_settings()).rebuild_vector_index()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"indexedChunks": indexed}


@router.post("/api/admin/knowledge/backup")
def backup_knowledge_vector(_: Annotated[UserAccount, Depends(require_admin)], db: Annotated[Session, Depends(get_db)]):
    try:
        snapshot = KnowledgeService(db, get_settings()).backup_vector_index()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"snapshot": snapshot}


@router.post("/api/admin/knowledge/file")
async def ingest_file(
    _: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile = File(...),
):
    settings = get_settings()
    data = await file.read(settings.upload_max_bytes + 1)
    if len(data) > settings.upload_max_bytes:
        raise HTTPException(413, f"文件超过大小限制（{settings.upload_max_bytes} bytes）")
    try:
        chunks = await run_in_threadpool(
            KnowledgeService(db, settings).ingest_file,
            file.filename or "uploaded-file",
            data,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - malformed PDFs and decoders
        raise HTTPException(400, f"文件解析失败：{type(exc).__name__}") from exc
    return KnowledgeIngestResponse(source=file.filename or "uploaded-file", chunks=chunks)
