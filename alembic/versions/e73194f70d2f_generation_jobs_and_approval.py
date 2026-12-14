"""generation_jobs_and_approval

Revision ID: e73194f70d2f
Revises: a71f9d0c3b58
Create Date: 2026-09-08 12:17:30.681163
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e73194f70d2f"
down_revision: str | None = "a71f9d0c3b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audio_analyses",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "draft_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("draft_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["draft_id"],
            ["content_drafts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("draft_id", "number"),
    )
    op.create_table(
        "final_approvals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.Integer(), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["draft_revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("revision_id", "asset_id"),
    )
    op.create_table(
        "generation_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("draft_id", sa.Integer(), nullable=True),
        sa.Column("revision_id", sa.Integer(), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("output_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("phase", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("token", sa.String(length=64), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["campaigns.id"],
        ),
        sa.ForeignKeyConstraint(
            ["draft_id"],
            ["content_drafts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["output_id"],
            ["assets.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["draft_revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["assets.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_index(
        op.f("ix_generation_jobs_campaign_id"),
        "generation_jobs",
        ["campaign_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_generation_jobs_state"), "generation_jobs", ["state"], unique=False
    )
    op.create_table(
        "generation_deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["generation_jobs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "attempt"),
    )
    op.add_column(
        "content_drafts",
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "content_drafts",
        sa.Column("clip_recipe_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "content_drafts", sa.Column("clip_revision_id", sa.Integer(), nullable=True)
    )

    op.execute("""
        INSERT INTO draft_revisions (draft_id, number, payload)
        SELECT id, revision, json_build_object(
            'hook', hook, 'caption', caption, 'hashtags', hashtags,
            'platform', lower(platform), 'hook_position', lower(hook_position))
        FROM content_drafts
    """)
    op.execute("""
        UPDATE content_drafts SET clip_state = 'FAILED',
        clip_error = 'Lavorazione legacy interrotta: riprova.'
        WHERE clip_state IN ('PENDING', 'RUNNING')
    """)
    op.execute(
        "UPDATE campaigns SET state = 'FAILED' WHERE state IN ('PENDING', 'RUNNING')"
    )


def downgrade() -> None:
    connection = op.get_bind()
    active = connection.scalar(
        sa.text(
            "SELECT count(*) FROM generation_jobs WHERE state IN "
            "('queued', 'running', 'cancel_requested')"
        )
    )
    if active:
        raise RuntimeError("Drain generation jobs before downgrade")
    op.drop_column("content_drafts", "clip_revision_id")
    op.drop_column("content_drafts", "clip_recipe_hash")
    op.drop_column("content_drafts", "revision")
    op.drop_table("generation_deliveries")
    op.drop_index(op.f("ix_generation_jobs_state"), table_name="generation_jobs")
    op.drop_index(op.f("ix_generation_jobs_campaign_id"), table_name="generation_jobs")
    op.drop_table("generation_jobs")
    op.drop_table("final_approvals")
    op.drop_table("draft_revisions")
    op.drop_table("audio_analyses")
