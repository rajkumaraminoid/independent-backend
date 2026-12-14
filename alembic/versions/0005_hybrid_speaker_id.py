"""Add voice_profiles table and speaker_names confidence/confirmation columns.

Revision ID: 0005_hybrid_speaker_id
Revises: 0004_stage4_dashboard_settings_admin
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_hybrid_speaker_id"
down_revision: Union[str, None] = "0004_stage4_dashboard_settings_admin"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("speaker_names", sa.Column("confidence", sa.Float(), nullable=True))
    op.add_column("speaker_names", sa.Column("matched_profile_id", sa.String(length=32), nullable=True))
    op.add_column("speaker_names", sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.create_table(
        "voice_profiles",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("owner_id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("embedding", sa.JSON(), nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("consent_given", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("consent_timestamp", sa.Float(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("updated", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_voice_profiles_owner_id", "voice_profiles", ["owner_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_voice_profiles_owner_id", table_name="voice_profiles")
    op.drop_table("voice_profiles")
    op.drop_column("speaker_names", "confirmed")
    op.drop_column("speaker_names", "matched_profile_id")
    op.drop_column("speaker_names", "confidence")
