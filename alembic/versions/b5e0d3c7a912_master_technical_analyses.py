"""Technical measurements of each master version.

Revision ID: b5e0d3c7a912
Revises: f2a7c09d413e
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "b5e0d3c7a912"
down_revision = "f2a7c09d413e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "master_technical_analyses",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=40), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["media_id"], ["track_media.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        "ix_master_technical_analyses_media_id",
        "master_technical_analyses",
        ["media_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_master_technical_analyses_media_id",
        table_name="master_technical_analyses",
    )
    op.drop_table("master_technical_analyses")
