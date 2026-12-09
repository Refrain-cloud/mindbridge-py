from __future__ import annotations

import logging
import threading

from app.core.config import Settings
from app.core.database import SessionLocal
from app.services.data_governance import DataGovernanceService


logger = logging.getLogger(__name__)


class MaintenanceWorker:
    """Periodic retention cleanup, disabled unless a retention window is set."""

    def __init__(self, settings: Settings, interval_seconds: float = 24 * 3600):
        self.settings = settings
        self.interval_seconds = max(300.0, float(interval_seconds))
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool(
            int(getattr(self.settings, "agent_trace_retention_days", 0)) > 0
            or int(getattr(self.settings, "chat_history_retention_days", 0)) > 0
        )

    def start(self) -> None:
        if not self.enabled or self.thread is not None:
            return
        self.thread = threading.Thread(target=self._loop, name="mindbridge-maintenance", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                db = SessionLocal()
                try:
                    result = DataGovernanceService(db, self.settings).purge_expired()
                    if result:
                        logger.info("Retention purge completed: %s", result)
                finally:
                    db.close()
            except Exception:
                logger.exception("Retention purge failed")
            self.stop_event.wait(self.interval_seconds)
