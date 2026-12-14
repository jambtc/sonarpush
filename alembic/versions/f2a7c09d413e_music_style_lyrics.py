"""Add editable music style lyrics scaffold.

Revision ID: f2a7c09d413e
Revises: d91f38a2c604
Create Date: 2026-10-06
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "f2a7c09d413e"
down_revision = "d91f38a2c604"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("music_style_lyrics", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tracks", "music_style_lyrics")
