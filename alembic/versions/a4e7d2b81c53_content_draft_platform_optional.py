"""La destinazione di un testo diventa facoltativa (SIP-0008, 2026-09-21).

Un testo che vale per tutte le destinazioni non ne ha una, e riempire la
colonna con un valore scelto a caso sarebbe un dato che mente. I testi gia'
archiviati conservano la loro: quando sono stati prodotti ce l'avevano
davvero, e la migrazione non li tocca.

Revision ID: a4e7d2b81c53
Revises: e1b9c4d72a30
Create Date: 2026-09-21
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "a4e7d2b81c53"
down_revision = "e1b9c4d72a30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "content_drafts",
        "platform",
        existing_type=sa.String(length=9),
        nullable=True,
    )


def downgrade() -> None:
    # Tornando indietro la colonna torna obbligatoria: i testi senza
    # destinazione non avrebbero un valore vero da ricevere, quindi si
    # rimuovono invece di inventarne uno.
    op.execute("DELETE FROM content_drafts WHERE platform IS NULL")
    op.alter_column(
        "content_drafts",
        "platform",
        existing_type=sa.String(length=9),
        nullable=False,
    )
