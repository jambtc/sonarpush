"""posizione dell'hook, sopra o sotto la waveform

Su una copertina con un volto, il testo in alto lo copre quasi sempre. La
posizione e' impressa nei pixel come il testo, quindi appartiene al draft e
concorre a stabilire se la clip e' ancora allineata (SIP-0008, SIP-0014).

Revision ID: a71f9d0c3b58
Revises: f6a2c81e4d90
Create Date: 2026-08-04
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a71f9d0c3b58"
down_revision: str | None = "f6a2c81e4d90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


HOOK_POSITION = sa.Enum("TOP", "BOTTOM", name="hookposition", native_enum=False)


def upgrade() -> None:
    op.add_column(
        "content_drafts",
        sa.Column(
            "hook_position", HOOK_POSITION, nullable=False, server_default="TOP"
        ),
    )
    op.add_column(
        "content_drafts", sa.Column("clip_hook_position", HOOK_POSITION, nullable=True)
    )
    # Le clip gia' renderizzate hanno l'hook in alto: era l'unica posizione
    # possibile. Senza questo, risulterebbero tutte disallineate.
    op.execute(
        "UPDATE content_drafts SET clip_hook_position = 'TOP' "
        "WHERE clip_asset_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("content_drafts", "clip_hook_position")
    op.drop_column("content_drafts", "hook_position")
