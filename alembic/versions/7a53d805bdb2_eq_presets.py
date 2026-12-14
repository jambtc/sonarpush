"""eq presets

Revision ID: 7a53d805bdb2
Revises: 2eeccf9f58be
Create Date: 2026-09-12 16:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7a53d805bdb2"
down_revision: str | None = "2eeccf9f58be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BAND_KEYS = (
    "bassi",
    "bassi_medi",
    "medio_bassi",
    "medi",
    "medio_alti",
    "presenza",
    "alti",
)

# Punto di partenza dichiarato in SIP-0030, non verificato su materiale
# reale: da tarare all'ascolto prima di considerarlo definitivo.
JAZZ_FUSION_GAINS = {
    "bassi": 1.5,
    "bassi_medi": -1.5,
    "medio_bassi": -1.0,
    "medi": 0.0,
    "medio_alti": 0.5,
    "presenza": 1.5,
    "alti": 1.5,
}

eq_presets = sa.table(
    "eq_presets",
    sa.column("owner_id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("gains", sa.JSON),
    sa.column("is_builtin", sa.Boolean),
)


def upgrade() -> None:
    op.create_table(
        "eq_presets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("gains", sa.JSON(), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.bulk_insert(
        eq_presets,
        [
            {
                "owner_id": None,
                "name": "Acoustic Neutral",
                "gains": dict.fromkeys(BAND_KEYS, 0.0),
                "is_builtin": True,
            },
            {
                "owner_id": None,
                "name": "Jazz Fusion / Strumentale",
                "gains": JAZZ_FUSION_GAINS,
                "is_builtin": True,
            },
        ],
    )


def downgrade() -> None:
    op.drop_table("eq_presets")
