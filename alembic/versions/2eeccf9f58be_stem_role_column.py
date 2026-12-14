"""stem role column

Revision ID: 2eeccf9f58be
Revises: 61e48da1b905
Create Date: 2026-09-12 15:04:48.203459
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "2eeccf9f58be"
down_revision: str | None = "61e48da1b905"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "track_media", sa.Column("stem_role", sa.String(length=16), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("track_media", "stem_role")
