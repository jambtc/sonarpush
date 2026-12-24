"""Plain-words explanation of a master's measurements, written by the LLM.

Revision ID: d7a2f5e9c134
Revises: c6f1e4d8b023
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "d7a2f5e9c134"
down_revision = "c6f1e4d8b023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "master_technical_analyses", sa.Column("explanation", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("master_technical_analyses", "explanation")
