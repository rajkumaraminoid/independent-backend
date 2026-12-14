"""Phase 2: add voice_profile_samples table for multi-sample voice profiles.

Revision ID: 0006_voice_profile_samples
Revises: 0005_hybrid_speaker_id
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_voice_profile_samples"
down_revision: Union[str, None] = "0005_hybrid_speaker_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "voice_profile_samples",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("profile_id", sa.String(length=32), nullable=False),
        sa.Column("recording_id", sa.String(length=32), nullable=True),
        sa.Column("embedding", sa.JSON(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["voice_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_voice_profile_samples_profile_id", "voice_profile_samples", ["profile_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_voice_profile_samples_profile_id", table_name="voice_profile_samples")
    op.drop_table("voice_profile_samples")
