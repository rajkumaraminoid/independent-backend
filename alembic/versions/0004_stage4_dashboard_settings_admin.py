"""Stage 4: add user preferences/is_active and org retention_days.

Revision ID: 0004_stage4_dashboard_settings_admin
Revises: 0003_stage3_intelligence
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_stage4_dashboard_settings_admin"
down_revision: Union[str, None] = "0003_stage3_intelligence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("users", sa.Column("default_language", sa.String(length=20), nullable=False, server_default="auto"))
    op.add_column("users", sa.Column("recording_quality", sa.String(length=20), nullable=False, server_default="standard"))
    op.add_column("users", sa.Column("default_speakers", sa.Integer(), nullable=False, server_default="2"))
    op.add_column("users", sa.Column("notifications_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("org_settings", sa.Column("retention_days", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("org_settings", "retention_days")
    op.drop_column("users", "notifications_enabled")
    op.drop_column("users", "default_speakers")
    op.drop_column("users", "recording_quality")
    op.drop_column("users", "default_language")
    op.drop_column("users", "is_active")
