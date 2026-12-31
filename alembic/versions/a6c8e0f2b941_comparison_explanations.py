"""Persist generated comparison prose by ordered version pair and profile.

Revision ID: a6c8e0f2b941
Revises: d7a2f5e9c134
"""

import sqlalchemy as sa

from alembic import op

revision = "a6c8e0f2b941"
down_revision = "d7a2f5e9c134"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tracks", sa.Column("comparison_explanations", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("tracks", "comparison_explanations")
