"""drop video recipes (SIP-0042)

Revision ID: b7d41c0ae512
Revises: 999703ab8437
Create Date: 2026-09-17 19:10:00.000000
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7d41c0ae512"
down_revision: str | None = "999703ab8437"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Lo storyboard esce dal prodotto: la tabella non ha piu' ne' produttori ne'
    # lettori. Le righe presenti non si buttano in silenzio — finiscono
    # nell'audit, che e' append-only, prima che la tabella sparisca.
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, track_id, version, scenes, settings, created_by, created_at "
            "FROM video_recipes ORDER BY id"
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
                "VALUES (:kind, :subject, :detail)"
            ),
            {
                "kind": "video_recipe.archived",
                "subject": f"track:{row['track_id']}",
                "detail": json.dumps(payload, ensure_ascii=False),
            },
        )

    op.drop_index(op.f("ix_video_recipes_track_id"), table_name="video_recipes")
    op.drop_table("video_recipes")


def downgrade() -> None:
    op.create_table(
        "video_recipes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("scenes", sa.JSON(), nullable=False),
        sa.Column(
            "settings", sa.JSON(), server_default=sa.text("'{}'::json"), nullable=False
        ),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("track_id", "version"),
    )
    op.create_index(
        op.f("ix_video_recipes_track_id"), "video_recipes", ["track_id"], unique=False
    )
    # Le righe tornano dall'audit, che l'upgrade ha scritto prima di cancellare.
    bind = op.get_bind()
    archived = bind.execute(
        sa.text(
            "SELECT detail FROM audit_events WHERE kind = 'video_recipe.archived' "
            "ORDER BY id"
        )
    ).scalars()
    # L'audit e' append-only: un ciclo upgrade/downgrade ripetuto lascia piu'
    # copie della stessa ricetta. Vince l'ultima scritta, una sola per id.
    latest: dict[int, dict] = {}
    for detail in archived:
        row = json.loads(detail)
        latest[row["id"]] = row
    for row in latest.values():
        bind.execute(
            sa.text(
                "INSERT INTO video_recipes "
                "(id, track_id, version, scenes, settings, created_by, created_at) "
                "VALUES (:id, :track_id, :version, :scenes, :settings, :created_by, "
                ":created_at)"
            ),
            {
                **row,
                "scenes": json.dumps(row["scenes"]),
                "settings": json.dumps(row["settings"]),
            },
        )
    bind.execute(
        sa.text(
            "SELECT setval(pg_get_serial_sequence('video_recipes', 'id'), "
            "COALESCE((SELECT MAX(id) FROM video_recipes), 1))"
        )
    )
