"""Preset personali dell'equalizzatore (SIP-0050).

La tabella nasce vuota anche per chi aveva preset prima di SIP-0044: quelli
contengono guadagni per le sette bande di allora, mentre l'equalizzatore ne ha
dieci, e convertirli vorrebbe dire inventarne tre. Restano nell'audit.

Revision ID: b6c1e93af240
Revises: a4e7d2b81c53
Create Date: 2026-09-21
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "b6c1e93af240"
down_revision = "a4e7d2b81c53"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eq_presets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("gains", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "name", name="uq_eq_preset_name"),
    )


def downgrade() -> None:
    op.drop_table("eq_presets")
