"""Initial MindBridge schema baseline.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-09
"""

from alembic import op

from app.core.database import Base
import app.models.entities  # noqa: F401 - register all tables


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Baseline for existing deployments. New schema changes should use
    # `alembic revision --autogenerate` and explicit op.* calls.
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
