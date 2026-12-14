"""Add local music style analysis to tracks.

Revision ID: d91f38a2c604
Revises: c8d4f1a70b39
Create Date: 2026-10-05
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "d91f38a2c604"
down_revision = "c8d4f1a70b39"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("music_style_analysis", sa.JSON(), nullable=True))
    op.add_column("tracks", sa.Column("music_style_prompt", sa.Text(), nullable=True))
    op.add_column(
        "tracks",
        sa.Column("music_style_generated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tracks", sa.Column("music_style_modified_by", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "tracks_music_style_modified_by_fkey",
        "tracks",
        "users",
        ["music_style_modified_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "tracks_music_style_modified_by_fkey", "tracks", type_="foreignkey"
    )
    op.drop_column("tracks", "music_style_modified_by")
    op.drop_column("tracks", "music_style_generated_at")
    op.drop_column("tracks", "music_style_prompt")
    op.drop_column("tracks", "music_style_analysis")
