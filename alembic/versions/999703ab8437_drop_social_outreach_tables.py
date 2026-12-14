"""drop social outreach tables

Revision ID: 999703ab8437
Revises: f19c30a7b246
Create Date: 2026-09-17 10:11:02.487671

Tabelle di SIP-0009 (pubblicazione social automatica), SIP-0010 (outreach
curatori) e SIP-0011 (ingest metriche), tutti chiusi il 2026-09-17. Nessun
codice le popolava: i task corrispondenti sollevavano NotImplementedError.
Verificato prima di scrivere questa migrazione che fossero vuote.

Il downgrade ricrea la struttura, non i dati: non ce n'erano.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "999703ab8437"
down_revision: str | None = "f19c30a7b246"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_STATE = sa.Enum(
    "pending", "running", "done", "failed", "cancelled", name="jobstate",
    native_enum=False,
)
PLATFORM = sa.Enum(
    "youtube", "tiktok", "instagram", name="platform", native_enum=False,
)


def upgrade() -> None:
    op.drop_table("outreach_messages")
    op.drop_table("curators")
    op.drop_table("publish_jobs")


def downgrade() -> None:
    op.create_table(
        "publish_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=True),
        sa.Column("platform", PLATFORM, nullable=False),
        sa.Column("state", JOB_STATE, nullable=False, index=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("remote_id", sa.String(length=255), nullable=True),
        sa.Column("remote_url", sa.String(length=1024), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["campaign_id"], ["campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], ondelete="SET NULL"),
    )
    op.create_table(
        "curators",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("playlist_id", sa.String(length=64), nullable=False, unique=True),
        sa.Column("playlist_name", sa.String(length=255), nullable=False),
        sa.Column("owner_name", sa.String(length=255), nullable=True),
        sa.Column("contact_email", sa.String(length=255), nullable=True),
        sa.Column("followers", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("genre_hint", sa.String(length=255), nullable=True),
        sa.Column("relevance_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("excluded", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("exclusion_reason", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_table(
        "outreach_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("curator_id", sa.Integer(), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("state", JOB_STATE, nullable=False, index=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["curator_id"], ["curators.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="CASCADE"),
    )
