"""reusable artist profiles

Revision ID: d21418ad0f31
Revises: 8c41a7d29e30
Create Date: 2026-09-15 14:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d21418ad0f31"
down_revision: str | None = "8c41a7d29e30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "artist_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("name_key", sa.String(length=255), nullable=False),
        sa.Column("existing_on_stores", sa.Boolean(), nullable=True),
        sa.Column(
            "links", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")
        ),
        sa.Column("notes", sa.String(length=1000), nullable=False, server_default=""),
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
    op.create_index(
        "ix_artist_profiles_name_key", "artist_profiles", ["name_key"], unique=True
    )
    op.add_column("tracks", sa.Column("artist_profile_id", sa.Integer(), nullable=True))
    op.create_index("ix_tracks_artist_profile_id", "tracks", ["artist_profile_id"])
    op.create_foreign_key(
        "tracks_artist_profile_id_fkey",
        "tracks",
        "artist_profiles",
        ["artist_profile_id"],
        ["id"],
        ondelete="SET NULL",
    )

    bind = op.get_bind()
    profiles_table = sa.table(
        "artist_profiles",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("name_key", sa.String),
        sa.column("existing_on_stores", sa.Boolean),
        sa.column("links", sa.JSON),
    )
    rows = bind.execute(sa.text("SELECT id, catalog FROM tracks ORDER BY id")).mappings()
    grouped: dict[str, dict] = {}
    track_keys: dict[int, str] = {}
    for row in rows:
        catalog = row["catalog"] or {}
        name = " ".join(str(catalog.get("artist") or "").split())
        if not name:
            continue
        key = name.casefold()
        track_keys[row["id"]] = key
        profile = grouped.setdefault(
            key,
            {
                "name": name,
                "existing": catalog.get("artist_profile_existing"),
                "links": {},
            },
        )
        if profile["existing"] is None:
            profile["existing"] = catalog.get("artist_profile_existing")
        for platform, field in (
            ("spotify", "spotify_artist_url"),
            ("apple_music", "apple_artist_url"),
        ):
            value = str(catalog.get(field) or "").strip()
            if value and platform not in profile["links"]:
                profile["links"][platform] = value

    profile_ids: dict[str, int] = {}
    for key, profile in grouped.items():
        profile_ids[key] = bind.execute(
            profiles_table.insert()
            .values(
                name=profile["name"],
                name_key=key,
                existing_on_stores=profile["existing"],
                links=profile["links"],
            )
            .returning(profiles_table.c.id)
        ).scalar_one()
    for track_id, key in track_keys.items():
        bind.execute(
            sa.text("UPDATE tracks SET artist_profile_id=:profile WHERE id=:track"),
            {"profile": profile_ids[key], "track": track_id},
        )


def downgrade() -> None:
    op.drop_constraint("tracks_artist_profile_id_fkey", "tracks", type_="foreignkey")
    op.drop_index("ix_tracks_artist_profile_id", table_name="tracks")
    op.drop_column("tracks", "artist_profile_id")
    op.drop_index("ix_artist_profiles_name_key", table_name="artist_profiles")
    op.drop_table("artist_profiles")
