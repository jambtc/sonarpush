"""Etichette, distributori ed enti di collecting (SIP-0059).

Converte i quattro enti scritti nel codice nei loro nomi: `entity` smette di
essere uno fra quattro valori e diventa il nome dell'ente, scelto da
un'anagrafica o scritto.

Revision ID: c8d4f1a70b39
Revises: b6c1e93af240
Create Date: 2026-09-22
"""

from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "c8d4f1a70b39"
down_revision = "b6c1e93af240"
branch_labels = None
depends_on = None

NAMES = {"soundreef": "Soundreef", "siae": "SIAE", "lea": "LEA", "altro": ""}


def _convert(mapping: dict[str, str]) -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, catalog FROM tracks WHERE catalog::text LIKE '%deposit%'")
    ).fetchall()
    for track_id, catalog in rows:
        data = catalog if isinstance(catalog, dict) else json.loads(catalog or "{}")
        deposit = data.get("deposit")
        if not isinstance(deposit, dict):
            continue
        entity = deposit.get("entity")
        if entity not in mapping:
            continue
        # "Altro" portava il nome vero nel campo accanto: e' quello che
        # l'autore intendeva, e diventa il nome dell'ente.
        replacement = mapping[entity] or (deposit.get("entity_name") or "")
        deposit["entity"] = replacement or None
        bind.execute(
            sa.text("UPDATE tracks SET catalog = :catalog WHERE id = :id"),
            {"catalog": json.dumps(data), "id": track_id},
        )


def upgrade() -> None:
    op.create_table(
        "business_parties",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("name_key", sa.String(length=255), nullable=False),
        sa.Column("is_label", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "is_distributor", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "is_collecting", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("website", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("notes", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name_key", name="uq_business_party_name"),
    )
    op.create_index("ix_business_parties_name_key", "business_parties", ["name_key"])
    _convert(NAMES)


def downgrade() -> None:
    # Un ente creato dall'autore non ha un valore vecchio a cui tornare:
    # resta come nome scritto, che e' meglio che cancellarlo.
    _convert({name: key for key, name in NAMES.items() if name})
    op.drop_index("ix_business_parties_name_key", table_name="business_parties")
    op.drop_table("business_parties")
