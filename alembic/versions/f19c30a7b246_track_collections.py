"""internal track collections

Revision ID: f19c30a7b246
Revises: d21418ad0f31
Create Date: 2026-09-16 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f19c30a7b246"
down_revision: str | None = "d21418ad0f31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "track_collections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("cover_media_id", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_table(
        "track_collection_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("collection_id", sa.Integer(), nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("position > 0", name="track_collection_item_order"),
        sa.ForeignKeyConstraint(
            ["collection_id"], ["track_collections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"]),
        sa.UniqueConstraint("collection_id", "position"),
        sa.UniqueConstraint("collection_id", "track_id"),
    )
    op.create_index(
        "ix_track_collection_items_collection_id",
        "track_collection_items",
        ["collection_id"],
    )
    op.create_index(
        "ix_track_collection_items_track_id", "track_collection_items", ["track_id"]
    )
    op.create_foreign_key(
        "track_collections_cover_media_id_fkey",
        "track_collections",
        "track_media",
        ["cover_media_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "track_collections_cover_media_id_fkey",
        "track_collections",
        type_="foreignkey",
    )
    op.drop_index(
        "ix_track_collection_items_track_id", table_name="track_collection_items"
    )
    op.drop_index(
        "ix_track_collection_items_collection_id",
        table_name="track_collection_items",
    )
    op.drop_table("track_collection_items")
    op.drop_table("track_collections")
