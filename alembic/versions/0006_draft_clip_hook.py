"""hook impresso nella clip

L'hook e' bruciato nei pixel del video: se viene corretto dopo il rendering,
la clip mostra ancora il testo vecchio e non c'e' modo di accorgersene senza
ricordare quale hook e' stato usato (SIP-0014).

Revision ID: f6a2c81e4d90
Revises: e58b1d3a7c22
Create Date: 2026-08-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f6a2c81e4d90"
down_revision: str | None = "e58b1d3a7c22"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("content_drafts", sa.Column("clip_hook", sa.Text(), nullable=True))
    # Le clip gia' renderizzate portano l'hook corrente: nessuna correzione
    # e' ancora possibile, quindi non possono divergere.
    op.execute(
        "UPDATE content_drafts SET clip_hook = hook WHERE clip_asset_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("content_drafts", "clip_hook")
