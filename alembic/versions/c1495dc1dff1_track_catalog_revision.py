"""track_catalog_revision

Revision ID: c1495dc1dff1
Revises: a9f69e0c95ad
Create Date: 2026-09-09 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c1495dc1dff1"
down_revision: str | None = "a9f69e0c95ad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks",
        sa.Column(
            "catalog_revision", sa.Integer(), nullable=False, server_default="0"
        ),
    )


def downgrade() -> None:
    op.drop_column("tracks", "catalog_revision")
