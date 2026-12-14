"""asset kind, derivazione e collegamento clip-draft

Introduce la distinzione fra master caricato e materiale promozionale
generato (SIP-0008), che e' cio' che rende esportabile il secondo senza
indebolire la regola di SIP-0005 sul primo.

Revision ID: b1c47f30a2d8
Revises: 4059a95e0616
Create Date: 2026-08-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b1c47f30a2d8"
down_revision: str | None = "4059a95e0616"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ASSET_KIND = sa.Enum("SOURCE", "DERIVED", name="assetkind", native_enum=False)


def upgrade() -> None:
    # server_default: le righe gia' presenti sono tutte master caricati a mano.
    op.add_column(
        "assets",
        sa.Column("kind", ASSET_KIND, nullable=False, server_default="SOURCE"),
    )
    op.add_column(
        "assets", sa.Column("derived_from_id", sa.Integer(), nullable=True)
    )
    op.create_index("ix_assets_kind", "assets", ["kind"])
    op.create_foreign_key(
        "fk_assets_derived_from_id",
        "assets",
        "assets",
        ["derived_from_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "content_drafts", sa.Column("clip_asset_id", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "fk_content_drafts_clip_asset_id",
        "content_drafts",
        "assets",
        ["clip_asset_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_content_drafts_clip_asset_id", "content_drafts", type_="foreignkey"
    )
    op.drop_column("content_drafts", "clip_asset_id")

    op.drop_constraint("fk_assets_derived_from_id", "assets", type_="foreignkey")
    op.drop_index("ix_assets_kind", table_name="assets")
    op.drop_column("assets", "derived_from_id")
    op.drop_column("assets", "kind")
