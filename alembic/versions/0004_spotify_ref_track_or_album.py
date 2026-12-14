"""riferimento Spotify: traccia o album

Un singolo su Spotify e' un album con dentro una traccia sola, e il link che
l'artista condivide dopo una release e' quello dell'album. Accettare solo i
link `/track/` rifiutava il caso piu' comune (SIP-0008).

Revision ID: d47a0c2e9b16
Revises: c93e5a1b7f04
Create Date: 2026-08-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d47a0c2e9b16"
down_revision: str | None = "c93e5a1b7f04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("tracks", "spotify_track_id", new_column_name="spotify_ref_id")
    op.add_column(
        "tracks", sa.Column("spotify_ref_type", sa.String(length=16), nullable=True)
    )
    # Tutto cio' che esisteva prima poteva essere solo una traccia.
    op.execute(
        "UPDATE tracks SET spotify_ref_type = 'track' WHERE spotify_ref_id IS NOT NULL"
    )


def downgrade() -> None:
    # I riferimenti ad album non hanno posto nello schema precedente: si
    # perdono, invece di restare travestiti da traccia e produrre chiamate
    # all'endpoint sbagliato.
    op.execute("UPDATE tracks SET spotify_ref_id = NULL WHERE spotify_ref_type = 'album'")
    op.drop_column("tracks", "spotify_ref_type")
    op.alter_column("tracks", "spotify_ref_id", new_column_name="spotify_track_id")
