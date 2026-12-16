"""add media trailer snapshots and change ledger

Revision ID: c4e8a1b7d902
Revises: 1bd1fccb7b21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a1b7d902"
down_revision: str | Sequence[str] | None = "1bd1fccb7b21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media_trailer_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("roots_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "media_trailer_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("previous_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("change_type", sa.String(length=24), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("net_bytes", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_media_trailer_changes_observed_at",
        "media_trailer_changes",
        ["observed_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_media_trailer_changes_observed_at", table_name="media_trailer_changes")
    op.drop_table("media_trailer_changes")
    op.drop_table("media_trailer_snapshots")
