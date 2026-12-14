"""drop eq presets (SIP-0044)

Revision ID: e1b9c4d72a30
Revises: c3f8a2d19b47
Create Date: 2026-09-20 09:00:00.000000
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e1b9c4d72a30"
down_revision: str | None = "c3f8a2d19b47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # I preset personali li ha creati l'autore: non spariscono in silenzio.
    # Quelli di sistema no, li generava il codice e non c'e' niente da salvare.
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, owner_id, name, gains, created_at FROM eq_presets "
            "WHERE is_builtin = false ORDER BY id"
        )
    ).mappings()
    for row in rows:
        payload = {
            key: (value.isoformat() if hasattr(value, "isoformat") else value)
            for key, value in dict(row).items()
        }
        bind.execute(
            sa.text(
                "INSERT INTO audit_events (kind, subject, detail) "
                "VALUES ('eq_preset.archived', :subject, :detail)"
            ),
            {
                "subject": f"user:{row['owner_id']}",
                "detail": json.dumps(payload, ensure_ascii=False),
            },
        )
    op.drop_table("eq_presets")


def downgrade() -> None:
    op.create_table(
        "eq_presets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("gains", sa.JSON(), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    bind = op.get_bind()
    archived = bind.execute(
        sa.text(
            "SELECT detail FROM audit_events WHERE kind = 'eq_preset.archived' "
            "ORDER BY id"
        )
    ).scalars()
    # Un ciclo ripetuto lascia piu' copie nell'audit: vale l'ultima per id.
    latest: dict[int, dict] = {}
    for detail in archived:
        row = json.loads(detail)
        latest[row["id"]] = row
    for row in latest.values():
        bind.execute(
            sa.text(
                "INSERT INTO eq_presets (id, owner_id, name, gains, is_builtin, "
                "created_at) VALUES (:id, :owner_id, :name, CAST(:gains AS json), "
                "false, :created_at)"
            ),
            {**row, "gains": json.dumps(row["gains"])},
        )
    bind.execute(
        sa.text(
            "SELECT setval(pg_get_serial_sequence('eq_presets', 'id'), "
            "COALESCE((SELECT MAX(id) FROM eq_presets), 1))"
        )
    )
