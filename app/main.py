import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app.api.routes import router
from app.core.bootstrap import create_schema, run_migrations, seed_data
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.maintenance import MaintenanceWorker
from app.core.metrics import observe_request, timer
from app.services.tool_queue import get_tool_queue_worker


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    await run_in_threadpool(run_migrations if settings.run_migrations else create_schema)
    db = SessionLocal()
    try:
        await run_in_threadpool(seed_data, db)
    finally:
        db.close()

    worker = get_tool_queue_worker(settings)
    worker.start()
    maintenance = MaintenanceWorker(settings)
    maintenance.start()
    app.state.tool_queue_worker = worker
    app.state.maintenance_worker = maintenance
    logger.info("MindBridge startup complete (env=%s)", settings.app_env)
    try:
        yield
    finally:
        worker = getattr(app.state, "tool_queue_worker", None)
        if worker is not None:
            worker.stop()
        maintenance = getattr(app.state, "maintenance_worker", None)
        if maintenance is not None:
            maintenance.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="MindBridge Python", version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def observability_and_security(request, call_next):
        settings = get_settings()
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        content_length = request.headers.get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > settings.max_request_bytes
            and request.method in {"POST", "PUT", "PATCH"}
        ):
            from fastapi.responses import JSONResponse

            response = JSONResponse(status_code=413, content={"detail": "Request body too large"})
        else:
            started = timer()
            try:
                response = await call_next(request)
            except Exception:
                observe_request(request.method, request.url.path, 500, timer() - started)
                raise
            if settings.metrics_enabled:
                observe_request(request.method, request.url.path, response.status_code, timer() - started)

        response.headers["X-Request-ID"] = request_id
        path = request.url.path
        if path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-store"
        if settings.security_headers_enabled:
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
            )
        return response

    app.include_router(router)
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


app = create_app()
