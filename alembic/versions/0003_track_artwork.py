"""copertina del brano

La copertina vive su un volume persistente, non nel vault: e' materiale gia'
pubblico sugli store e non ha motivo di scadere con il master (SIP-0008).

Revision ID: c93e5a1b7f04
Revises: b1c47f30a2d8
Create Date: 2026-08-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c93e5a1b7f04"
down_revision: str | None = "b1c47f30a2d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks", sa.Column("artwork_path", sa.String(length=1024), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("tracks", "artwork_path")
