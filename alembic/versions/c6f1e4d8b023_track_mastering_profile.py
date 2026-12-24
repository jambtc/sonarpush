"""Mastering profile chosen for each track.

Revision ID: c6f1e4d8b023
Revises: b5e0d3c7a912
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "c6f1e4d8b023"
down_revision = "b5e0d3c7a912"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("mastering_profile", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tracks", "mastering_profile")
