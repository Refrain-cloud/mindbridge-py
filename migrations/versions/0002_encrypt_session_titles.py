"""Widen chat session titles for optional application-level encryption.

Revision ID: 0002_encrypt_titles
Revises: 0001_initial
Create Date: 2026-12-09
"""

import sqlalchemy as sa
from alembic import op


revision = "0002_encrypt_titles"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        op.alter_column(
            "chat_sessions",
            "title",
            existing_type=sa.String(length=160),
            type_=sa.Text(),
            existing_nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "mysql":
        op.alter_column(
            "chat_sessions",
            "title",
            existing_type=sa.Text(),
            type_=sa.String(length=160),
            existing_nullable=False,
        )
