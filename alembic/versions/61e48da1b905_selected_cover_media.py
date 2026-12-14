"""selected cover media

Revision ID: 61e48da1b905
Revises: c1495dc1dff1
Create Date: 2026-09-12 10:18:45.639807
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "61e48da1b905"
down_revision: str | None = "c1495dc1dff1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks", sa.Column("selected_cover_media_id", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "tracks_selected_cover_media_fk",
        "tracks",
        "track_media",
        ["selected_cover_media_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Nessun backfill: NULL vale "nessuna scelta esplicita ancora", e
    # `generation.track_cover()` ricade sul comportamento pre-SIP-0027
    # (ultima versione disponibile) finche' l'autore non sceglie esplicitamente.


def downgrade() -> None:
    op.drop_constraint("tracks_selected_cover_media_fk", "tracks", type_="foreignkey")
    op.drop_column("tracks", "selected_cover_media_id")
