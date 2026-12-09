import logging
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import Base, engine
from app.core.security import hash_password
from app.models.entities import UserAccount
from app.services.knowledge import KnowledgeService


logger = logging.getLogger(__name__)


def create_schema() -> None:
    Base.metadata.create_all(bind=engine)


def run_migrations() -> None:
    """Apply Alembic migrations. Used when RUN_MIGRATIONS=true."""
    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
    command.upgrade(config, "head")


def _bootstrap_password(configured: str, development_default: str, name: str) -> str:
    settings = get_settings()
    if configured.strip():
        return configured.strip()
    if settings.is_production:
        raise RuntimeError(
            f"Production startup requires BOOTSTRAP_{name.upper()}_PASSWORD; "
            "set it in the environment or create users before starting."
        )
    return development_default


def seed_data(db: Session) -> None:
    settings = get_settings()
    if db.query(UserAccount).count() == 0 and settings.bootstrap_default_users:
        admin_password = _bootstrap_password(settings.bootstrap_admin_password, "admin123", "admin")
        student_password = _bootstrap_password(settings.bootstrap_student_password, "student123", "student")
        admin = UserAccount(
            username="admin",
            display_name="Counselor Admin",
            password_hash=hash_password(admin_password),
        )
        admin.roles = {"ROLE_ADMIN", "ROLE_USER"}
        student = UserAccount(
            username="student",
            display_name="Demo Student",
            password_hash=hash_password(student_password),
        )
        student.roles = {"ROLE_USER"}
        db.add_all([admin, student])
        db.commit()
        if not settings.is_production:
            logger.warning(
                "Seeded development accounts admin/student. Set BOOTSTRAP_*_PASSWORD and "
                "BOOTSTRAP_DEFAULT_USERS=false before production deployment."
            )

    service = KnowledgeService(db, settings)
    root = Path(__file__).resolve().parents[1]
    for file in sorted((root / "knowledge").glob("*.md")):
        service.ensure_source(file.name, file.read_text(encoding="utf-8"))
