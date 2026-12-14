"""track_media_photo_collection

Revision ID: 5a12ff613224
Revises: a8407f12c9e4
Create Date: 2026-09-09 14:12:46.590345
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "5a12ff613224"
down_revision: str | None = "a8407f12c9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "track_media", sa.Column("photo_role", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "track_media", sa.Column("caption", sa.String(length=500), nullable=True)
    )
    op.add_column("track_media", sa.Column("focal_x", sa.Float(), nullable=True))
    op.add_column("track_media", sa.Column("focal_y", sa.Float(), nullable=True))
    op.add_column(
        "track_media",
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
    )
    # Backfill: ordine di caricamento esistente come ordine iniziale, cosi'
    # il riordino parte da uno stato coerente invece che da tutti zero.
    op.execute(
        """
        UPDATE track_media t SET sort_order = sub.rn
        FROM (
            SELECT id, row_number() OVER (
                PARTITION BY track_id, role ORDER BY version
            ) AS rn
            FROM track_media
            WHERE role = 'photo'
        ) sub
        WHERE t.id = sub.id
        """
    )


def downgrade() -> None:
    op.drop_column("track_media", "sort_order")
    op.drop_column("track_media", "focal_y")
    op.drop_column("track_media", "focal_x")
    op.drop_column("track_media", "caption")
    op.drop_column("track_media", "photo_role")
