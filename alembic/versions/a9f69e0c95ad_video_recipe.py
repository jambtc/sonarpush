"""video_recipe

Revision ID: a9f69e0c95ad
Revises: 5a12ff613224
Create Date: 2026-09-09 15:02:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9f69e0c95ad"
down_revision: str | None = "5a12ff613224"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "video_recipes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("scenes", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("track_id", "version"),
    )
    op.create_index(
        op.f("ix_video_recipes_track_id"), "video_recipes", ["track_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_video_recipes_track_id"), table_name="video_recipes")
    op.drop_table("video_recipes")
