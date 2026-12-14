"""Stage 2: add recording tags/language_hint and org_settings table.

Revision ID: 0002_stage2_record_library_detail
Revises: 0001_initial_schema
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_stage2_record_library_detail"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("recordings", sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("recordings", sa.Column("language_hint", sa.String(length=20), nullable=False, server_default="auto"))
    op.create_table(
        "org_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("recording_notice_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("recording_notice_text", sa.String(length=500), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("org_settings")
    op.drop_column("recordings", "language_hint")
    op.drop_column("recordings", "tags")
