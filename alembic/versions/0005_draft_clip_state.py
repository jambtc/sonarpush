"""stato del rendering della clip

Senza uno stato esplicito, un rendering fallito e uno mai avviato sono
indistinguibili: `clip_asset_id` resta NULL in entrambi i casi e la UI
aspetterebbe per sempre (SIP-0014).

Revision ID: e58b1d3a7c22
Revises: d47a0c2e9b16
Create Date: 2026-08-03
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e58b1d3a7c22"
down_revision: str | None = "d47a0c2e9b16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


JOB_STATE = sa.Enum(
    "PENDING",
    "RUNNING",
    "DONE",
    "FAILED",
    "CANCELLED",
    name="jobstate",
    native_enum=False,
)


def upgrade() -> None:
    op.add_column("content_drafts", sa.Column("clip_state", JOB_STATE, nullable=True))
    op.add_column("content_drafts", sa.Column("clip_error", sa.Text(), nullable=True))
    # Le clip gia' presenti sono per definizione riuscite.
    op.execute(
        "UPDATE content_drafts SET clip_state = 'DONE' WHERE clip_asset_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("content_drafts", "clip_error")
    op.drop_column("content_drafts", "clip_state")
