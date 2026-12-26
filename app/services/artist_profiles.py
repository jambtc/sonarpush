"""Canonical artist identities shared by tracks and distribution snapshots."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ArtistProfile, AuditEvent, Track
from app.services import generation as g
from app.web import translate_format

PLATFORMS = {
    "spotify": "Spotify",
    "apple_music": "Apple Music",
    "youtube": "YouTube",
    "itunes": "iTunes Store",
    "youtube_music": "YouTube Music",
    "amazon_music": "Amazon Music",
    "deezer": "Deezer",
    "tidal": "TIDAL",
    "website": "Sito ufficiale",
}


# Match public artist pages locally. Never fetch user-supplied links.
_ARTIST_PAGES = {
    "spotify": r"open\.spotify\.com/(?:intl-[a-z]{2}/)?artist/[A-Za-z0-9]+",
    "apple_music": r"music\.apple\.com/(?:[a-z]{2}/)?artist/(?:[^/]+/)?[\w-]+",
    "itunes": r"itunes\.apple\.com/(?:[a-z]{2}/)?artist/(?:[^/]+/)?[\w-]+",
    "youtube": r"(?:(?:www|m)\.)?youtube\.com/(?:@[^/]+|(?:channel|c)/[^/]+)",
    "youtube_music": r"music\.youtube\.com/(?:channel/[^/]+|@[^/]+)",
    "amazon_music": (
        r"music\.amazon\.(?:com|co\.uk|co\.jp|com\.au|com\.br|com\.mx|"
        r"it|de|es|fr|ca|in|nl|se|pl|be)"
        r"/artists/[A-Za-z0-9]+(?:/[^/]+)?"
    ),
    "deezer": r"(?:www\.)?deezer\.com/(?:[a-z]{2}/)?artist/\d+",
    "tidal": r"(?:(?:www|listen)\.)?tidal\.com/(?:browse/)?artist/\d+",
}


def _valid_link(platform: str, value: str) -> bool:
    try:
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.port not in (None, 443)
            or "\\" in value
            or any(c.isspace() or not c.isprintable() for c in value)
        ):
            return False
    except ValueError:
        return False
    if platform == "website":
        return True
    path = unquote(url.path).removesuffix("/")
    if "\\" in path or any(part in (".", "..") for part in path.split("/")):
        return False
    return re.fullmatch(_ARTIST_PAGES[platform], url.hostname + path) is not None


class ArtistProfileError(ValueError):
    pass


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def clean_links(values: dict) -> dict[str, str]:
    unknown = set(values) - set(PLATFORMS)
    if unknown:
        raise ArtistProfileError("Piattaforma artista non supportata.")
    links: dict[str, str] = {}
    for platform in PLATFORMS:
        value = str(values.get(platform) or "").strip()
        if not value:
            continue
        if (
            len(value) > 512
            or not _valid_link(platform, value)
            or value in links.values()
        ):
            raise ArtistProfileError(
                translate_format(
                    "Enter a unique HTTPS profile link for {platform}.",
                    {"platform": PLATFORMS[platform]},
                )
            )
        links[platform] = value
    return links


def payload(profile: ArtistProfile) -> dict:
    return {
        "id": profile.id,
        "name": profile.name,
        "existing_on_stores": profile.existing_on_stores,
        "links": profile.links or {},
        "notes": profile.notes,
        "track_count": getattr(profile, "track_count", None),
        "updated_at": profile.updated_at.isoformat(),
    }


def list_all(session: Session) -> list[dict]:
    rows = session.execute(
        select(ArtistProfile, func.count(Track.id).label("track_count"))
        .outerjoin(Track, Track.artist_profile_id == ArtistProfile.id)
        .group_by(ArtistProfile.id)
        .order_by(ArtistProfile.name)
    )
    result = []
    for profile, track_count in rows:
        item = payload(profile)
        item["track_count"] = int(track_count)
        result.append(item)
    return result


def catalog_fields(profile: ArtistProfile | None) -> dict:
    links = profile.links if profile else {}
    return {
        "artist": profile.name if profile else "",
        "artist_profile_existing": profile.existing_on_stores if profile else None,
        "spotify_artist_url": links.get("spotify", ""),
        "apple_artist_url": links.get("apple_music", ""),
    }


def save(
    session: Session,
    profile: ArtistProfile,
    *,
    name: str,
    existing_on_stores: bool | None,
    links: dict,
    notes: str,
    user_id: int,
) -> ArtistProfile:
    is_new = profile.id is None
    clean_name = " ".join(name.split())
    if not clean_name:
        raise ArtistProfileError("Nome artista obbligatorio.")
    key = name_key(clean_name)
    if len(clean_name) > 255 or len(key) > 255:
        raise ArtistProfileError("Nome artista troppo lungo.")
    duplicate = session.scalar(
        select(ArtistProfile).where(
            ArtistProfile.name_key == key, ArtistProfile.id != (profile.id or 0)
        )
    )
    if duplicate:
        raise ArtistProfileError("Esiste già un profilo con questo nome.")
    profile.name = clean_name
    profile.name_key = key
    profile.existing_on_stores = existing_on_stores
    profile.links = clean_links(links)
    profile.notes = notes.strip()
    profile.updated_at = datetime.now(UTC)
    session.add(profile)
    session.flush()

    linked = list(
        session.scalars(select(Track).where(Track.artist_profile_id == profile.id))
    )
    fields = catalog_fields(profile)
    for track in linked:
        track.catalog = {**track.catalog, **fields}
        track.catalog_revision += 1
        g.touch(session, track.id)
    session.add(
        AuditEvent(
            kind="artist_profile.created" if is_new else "artist_profile.updated",
            subject=f"artist_profile:{profile.id}",
            detail=f"user={user_id} tracks={len(linked)}",
        )
    )
    session.commit()
    return profile


def delete(session: Session, profile: ArtistProfile, user_id: int) -> None:
    linked = session.scalar(
        select(func.count())
        .select_from(Track)
        .where(Track.artist_profile_id == profile.id)
    )
    if linked:
        raise ArtistProfileError("Profilo usato da uno o più brani: cambiali prima.")
    profile_id = profile.id
    session.delete(profile)
    session.add(
        AuditEvent(
            kind="artist_profile.deleted",
            subject=f"artist_profile:{profile_id}",
            detail=f"user={user_id}",
        )
    )
    session.commit()
