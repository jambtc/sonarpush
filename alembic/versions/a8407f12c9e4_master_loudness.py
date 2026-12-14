"""master loudness analysis, normalization and explicit selection

Revision ID: a8407f12c9e4
Revises: dcf66995a8fb
Create Date: 2026-09-09 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a8407f12c9e4"
down_revision: str | None = "dcf66995a8fb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tracks", sa.Column("selected_master_media_id", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "tracks_selected_master_media_fk",
        "tracks",
        "track_media",
        ["selected_master_media_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "master_loudness_analyses",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("profile", sa.String(length=64), nullable=False),
        sa.Column("target_lufs", sa.Float(), nullable=False),
        sa.Column("true_peak_ceiling_dbtp", sa.Float(), nullable=False),
        sa.Column("integrated_lufs", sa.Float(), nullable=False),
        sa.Column("true_peak_dbtp", sa.Float(), nullable=False),
        sa.Column("lra_lu", sa.Float(), nullable=False),
        sa.Column("threshold_lufs", sa.Float(), nullable=False),
        sa.Column("target_offset_db", sa.Float(), nullable=False),
        sa.Column("loudness_status", sa.String(length=24), nullable=False),
        sa.Column("peak_status", sa.String(length=24), nullable=False),
        sa.Column("measured", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["media_id"], ["track_media.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        "ix_master_loudness_analyses_media_id",
        "master_loudness_analyses",
        ["media_id"],
    )
    # Conserva il comportamento pre-SIP-0024: ogni brano parte con l'ultima
    # versione master disponibile gia' scelta. Dopo, ogni cambio e' esplicito.
    op.execute(
        """
        UPDATE tracks AS track
        SET selected_master_media_id = candidate.id
        FROM (
            SELECT DISTINCT ON (track_id) id, track_id
            FROM track_media
            WHERE role = 'master'
              AND deleted_at IS NULL
              AND storage_path IS NOT NULL
            ORDER BY track_id, version DESC, id DESC
        ) AS candidate
        WHERE candidate.track_id = track.id
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    active = bind.scalar(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1 FROM generation_jobs
                WHERE kind IN ('loudness', 'normalize')
                  AND state IN ('queued', 'running', 'cancel_requested')
            )
            """
        )
    )
    if active:
        raise RuntimeError(
            "Impossibile rimuovere SIP-0024 con job loudness attivi."
        )
    selection_would_change = bind.scalar(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM tracks AS track
                WHERE track.selected_master_media_id IS DISTINCT FROM (
                    SELECT media.id
                    FROM track_media AS media
                    WHERE media.track_id = track.id
                      AND media.role = 'master'
                    ORDER BY media.version DESC, media.id DESC
                    LIMIT 1
                )
            )
            """
        )
    )
    if selection_would_change:
        raise RuntimeError(
            "Impossibile rimuovere SIP-0024: il vecchio codice cambierebbe "
            "la versione master scelta."
        )
    op.drop_index(
        "ix_master_loudness_analyses_media_id",
        table_name="master_loudness_analyses",
    )
    op.drop_table("master_loudness_analyses")
    op.drop_constraint(
        "tracks_selected_master_media_fk", "tracks", type_="foreignkey"
    )
    op.drop_column("tracks", "selected_master_media_id")
