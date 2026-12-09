from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agents.harness import ChatSessionNotFound, MindBridgeAgentHarness
from app.core.config import Settings
from app.models.entities import UserAccount
from app.schemas.dtos import ChatRequest, ChatStreamEvent
from app.services.ai import AiClient, split_text


logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 10.0


class ChatService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.ai = AiClient(settings)
        self.agent_harness = MindBridgeAgentHarness(db, settings)

    async def stream_chat(self, user: UserAccount, request: ChatRequest):
        # The agent pipeline is synchronous (SQLAlchemy + httpx + Chroma). Run it
        # in the threadpool so a single slow model call cannot block the event loop.
        run_task = asyncio.create_task(run_in_threadpool(self.agent_harness.run, user, request))

        def _consume_exception(task: asyncio.Task) -> None:
            if task.cancelled():
                return
            try:
                task.exception()
            except Exception:  # noqa: BLE001 - already handled in the loop or logged
                pass

        run_task.add_done_callback(_consume_exception)
        outcome = None
        try:
            while outcome is None:
                try:
                    outcome = await asyncio.wait_for(asyncio.shield(run_task), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                except ChatSessionNotFound:
                    yield sse("error", ChatStreamEvent(type="error", message="会话不存在或无权访问").model_dump())
                    return
                except ValueError as exc:
                    yield sse("error", ChatStreamEvent(type="error", message=str(exc)).model_dump())
                    return
                except Exception as exc:  # noqa: BLE001 - surface a safe SSE error to the client
                    logger.exception("Agent run failed")
                    yield sse("error", ChatStreamEvent(type="error", message=f"服务暂时不可用：{type(exc).__name__}").model_dump())
                    return
        except asyncio.CancelledError:
            # Let the shielded agent run finish so its DB session is not torn
            # down mid-transaction when the student closes the page.
            try:
                await run_task
            except Exception:  # noqa: BLE001 - already logged by the task
                pass
            raise

        yield sse("meta", ChatStreamEvent(type="meta", sessionId=outcome.session.public_id).model_dump(by_alias=True))

        # Queue-backed tool dispatch happens inside harness.run() before the
        # stream starts. The MCP fallback is awaited here for the same reason.
        try:
            await self.agent_harness.dispatch_tools(outcome.tool_plan)
        except Exception as exc:  # noqa: BLE001 - never break the student reply
            logger.warning(
                "Post-response tool dispatch failed for session=%s report_id=%s: %s",
                outcome.session.public_id,
                outcome.report_id,
                exc,
                exc_info=True,
            )

        assistant: list[str] = []

        async def tokens():
            if outcome.direct_response is not None:
                for token in split_text(outcome.direct_response, 12):
                    yield token
                return
            async for token in self.ai.stream(outcome.response_messages):
                yield token

        try:
            async for token in tokens():
                assistant.append(token)
                yield sse("token", ChatStreamEvent(type="token", sessionId=outcome.session.public_id, content=token).model_dump())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - send a structured error event
            logger.exception("Token streaming failed for session=%s", outcome.session.public_id)
            yield sse("error", ChatStreamEvent(type="error", message=f"回复生成中断：{type(exc).__name__}").model_dump())
        finally:
            if assistant:
                await run_in_threadpool(
                    self.agent_harness.save_assistant_message,
                    user,
                    outcome.session,
                    "".join(assistant),
                )

        yield sse("done", ChatStreamEvent(type="done", sessionId=outcome.session.public_id).model_dump())


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
