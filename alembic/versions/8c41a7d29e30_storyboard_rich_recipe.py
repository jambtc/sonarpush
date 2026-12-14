"""storyboard rich recipe

Revision ID: 8c41a7d29e30
Revises: 7a53d805bdb2
Create Date: 2026-09-15 09:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "8c41a7d29e30"
down_revision: str | None = "7a53d805bdb2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "video_recipes",
        sa.Column(
            "settings", sa.JSON(), server_default=sa.text("'{}'::json"), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("video_recipes", "settings")
