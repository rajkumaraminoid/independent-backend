"""Stage 3: add user summary_style and action_items table.

Revision ID: 0003_stage3_intelligence
Revises: 0002_stage2_record_library_detail
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_stage3_intelligence"
down_revision: Union[str, None] = "0002_stage2_record_library_detail"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("summary_style", sa.String(length=20), nullable=False, server_default="standard"))
    op.create_table(
        "action_items",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("recording_id", sa.String(length=32), nullable=False),
        sa.Column("owner_id", sa.String(length=32), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("owner", sa.String(length=80), nullable=False),
        sa.Column("due_date", sa.String(length=40), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("unsupported", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created", sa.Float(), nullable=False),
        sa.Column("updated", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recording_id"], ["recordings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_action_items_owner_id", "action_items", ["owner_id"], unique=False)
    op.create_index("ix_action_items_recording_id", "action_items", ["recording_id"], unique=False)
    op.create_index("ix_action_items_status", "action_items", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_action_items_status", table_name="action_items")
    op.drop_index("ix_action_items_recording_id", table_name="action_items")
    op.drop_index("ix_action_items_owner_id", table_name="action_items")
    op.drop_table("action_items")
    op.drop_column("users", "summary_style")
