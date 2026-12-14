"""track_work_status

Revision ID: dcf66995a8fb
Revises: b3276308dcda
Create Date: 2026-09-08 21:39:31.994078
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "dcf66995a8fb"
down_revision: str | None = "b3276308dcda"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("tracks", sa.Column("closed_by", sa.Integer(), nullable=True))
    op.add_column("tracks", sa.Column("close_reason", sa.Text(), nullable=True))
    op.add_column(
        "tracks",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_foreign_key("tracks_closed_by_fk", "tracks", "users", ["closed_by"], ["id"])
    op.create_index("ix_tracks_closed_at", "tracks", ["closed_at"])
    op.create_index("ix_tracks_updated_at", "tracks", ["updated_at"])
    # Backfill: attivita' nota per il brano, non "adesso" per ogni riga
    # esistente, altrimenti l'ordinamento iniziale sarebbe casuale.
    op.execute(
        """
        UPDATE tracks t SET updated_at = GREATEST(
            t.created_at,
            COALESCE(
                (SELECT MAX(created_at) FROM track_media WHERE track_id = t.id),
                t.created_at
            ),
            COALESCE(
                (SELECT MAX(created_at) FROM campaigns WHERE track_id = t.id),
                t.created_at
            )
        )
        """
    )


def downgrade() -> None:
    op.drop_index("ix_tracks_updated_at", table_name="tracks")
    op.drop_index("ix_tracks_closed_at", table_name="tracks")
    op.drop_constraint("tracks_closed_by_fk", "tracks", type_="foreignkey")
    op.drop_column("tracks", "updated_at")
    op.drop_column("tracks", "close_reason")
    op.drop_column("tracks", "closed_by")
    op.drop_column("tracks", "closed_at")
