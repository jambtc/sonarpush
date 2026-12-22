"""Ordered internal playlists, deliberately separate from distributed releases."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    Track,
    TrackCollection,
    TrackCollectionItem,
    TrackMedia,
)
from app.services import audio_preview, distribution, generation, track_archive

MAX_TRACKS = 500


class CollectionError(ValueError):
    pass


def items(session: Session, collection_id: int) -> list[TrackCollectionItem]:
    return list(
        session.scalars(
            select(TrackCollectionItem)
            .where(TrackCollectionItem.collection_id == collection_id)
            .order_by(TrackCollectionItem.position)
        )
    )


def _validate_tracks(session: Session, track_ids: list[int]) -> list[Track]:
    if len(track_ids) > MAX_TRACKS:
        raise CollectionError(
            f"Una playlist può contenere al massimo {MAX_TRACKS} brani."
        )
    if len(track_ids) != len(set(track_ids)):
        raise CollectionError("Lo stesso brano non può comparire due volte.")
    tracks = list(session.scalars(select(Track).where(Track.id.in_(track_ids))))
    by_id = {track.id: track for track in tracks}
    if len(by_id) != len(track_ids):
        raise CollectionError("Uno o più brani non esistono.")
    return [by_id[track_id] for track_id in track_ids]


def save(
    session: Session,
    collection: TrackCollection,
    *,
    title: str,
    description: str,
    cover_media_id: int | None,
    track_ids: list[int],
    expected_revision: int | None,
    user_id: int,
) -> TrackCollection:
    clean_title = " ".join(title.split())
    if not clean_title:
        raise CollectionError("Nome playlist obbligatorio.")
    if len(clean_title) > 255:
        raise CollectionError("Nome playlist troppo lungo.")
    if len(description) > 2000:
        raise CollectionError("Descrizione troppo lunga.")
    is_new = collection.id is None
    if not is_new and expected_revision != collection.revision:
        raise CollectionError("Playlist modificata altrove: ricarica la pagina.")
    tracks = _validate_tracks(session, track_ids)
    if cover_media_id is not None:
        cover = session.get(TrackMedia, cover_media_id)
        if (
            cover is None
            or cover.role != "cover"
            or cover.track_id not in set(track_ids)
            or not track_archive.available(cover)
        ):
            raise CollectionError("Copertina non disponibile per questa playlist.")

    collection.title = clean_title
    collection.description = description.strip()
    collection.cover_media_id = cover_media_id
    collection.revision = 0 if is_new else collection.revision + 1
    collection.updated_at = datetime.now(UTC)
    session.add(collection)
    session.flush()
    session.execute(
        delete(TrackCollectionItem).where(
            TrackCollectionItem.collection_id == collection.id
        )
    )
    session.flush()
    for position, track in enumerate(tracks, 1):
        session.add(
            TrackCollectionItem(
                collection_id=collection.id, track_id=track.id, position=position
            )
        )
    session.add(
        AuditEvent(
            kind="collection.created" if is_new else "collection.updated",
            subject=f"collection:{collection.id}",
            detail=f"user={user_id} tracks={len(tracks)}",
        )
    )
    generation.touch(session, *track_ids)
    session.commit()
    return collection


def list_all(session: Session) -> list[dict]:
    """Le playlist, con i brani che contengono: serve a chi aggiunge."""
    rows = session.scalars(select(TrackCollection).order_by(TrackCollection.title))
    return [
        {
            "id": row.id,
            "title": row.title,
            "track_ids": [item.track_id for item in items(session, row.id)],
        }
        for row in rows
    ]


def add_track(
    session: Session, collection: TrackCollection, track: Track, user_id: int
) -> bool:
    """Aggiunge un brano in fondo, senza toccare il resto (SIP-0052).

    Il salvataggio completo vuole l'elenco intero e il numero di revisione:
    due autori che aggiungono un brano diverso nello stesso momento si
    sovrascriverebbero. Aggiungere non ha bisogno di sapere cosa c'e' dentro.
    """
    rows = items(session, collection.id)
    if any(row.track_id == track.id for row in rows):
        return False
    session.add(
        TrackCollectionItem(
            collection_id=collection.id,
            track_id=track.id,
            position=max((row.position for row in rows), default=0) + 1,
        )
    )
    collection.revision += 1
    session.add(
        AuditEvent(
            kind="collection.track_added",
            subject=f"collection:{collection.id}",
            detail=f"track={track.id} user={user_id}",
        )
    )
    session.flush()
    return True


def remove_track(
    session: Session, collection: TrackCollection, track: Track, user_id: int
) -> bool:
    """Rimuove un brano e ricompatta l'ordine della playlist."""
    rows = items(session, collection.id)
    if not any(row.track_id == track.id for row in rows):
        return False
    remaining = [row.track_id for row in rows if row.track_id != track.id]
    session.execute(
        delete(TrackCollectionItem).where(
            TrackCollectionItem.collection_id == collection.id
        )
    )
    session.flush()
    for position, track_id in enumerate(remaining, 1):
        session.add(
            TrackCollectionItem(
                collection_id=collection.id,
                track_id=track_id,
                position=position,
            )
        )
    collection.revision += 1
    collection.updated_at = datetime.now(UTC)
    session.add(
        AuditEvent(
            kind="collection.track_removed",
            subject=f"collection:{collection.id}",
            detail=f"track={track.id} user={user_id}",
        )
    )
    generation.touch(session, track.id)
    session.flush()
    return True


def remove(session: Session, collection: TrackCollection, user_id: int) -> None:
    track_ids = [item.track_id for item in items(session, collection.id)]
    collection_id = collection.id
    session.delete(collection)
    session.add(
        AuditEvent(
            kind="collection.deleted",
            subject=f"collection:{collection_id}",
            detail=f"user={user_id}",
        )
    )
    generation.touch(session, *track_ids)
    session.commit()


def listening_url(master: TrackMedia | None) -> str | None:
    """La copia MP3 quando e' pronta, altrimenti il master (SIP-0086).

    Il master resta la riserva: l'ascolto non aspetta mai il worker.
    """
    if master is None or not track_archive.available(master):
        return None
    ready = audio_preview.listening_ready(master)
    if audio_preview.needs_listening_copy(master) and ready:
        return f"/api/catalog/media/{master.id}/listen"
    return f"/api/catalog/media/{master.id}/preview"


def offline_url(master: TrackMedia | None) -> str | None:
    """What the phone saves to judge the master before release (SIP-0094).

    Lossless: a FLAC copy made on request, or the master itself when it is
    already FLAC or MP3. The address carries the master id, so a new master
    means a new copy to save.
    """
    if master is None or not track_archive.available(master):
        return None
    if audio_preview.needs_lossless_copy(master):
        return f"/api/catalog/media/{master.id}/lossless"
    if master.content_type.startswith("audio/"):
        return f"/api/catalog/media/{master.id}/preview"
    return None


def artwork_url(track: Track) -> str | None:
    """Miniatura quadrata per la schermata di blocco e l'auto (SIP-0089).

    L'indirizzo cambia con il brano, cosi' il telefono non tiene una
    copertina vecchia.
    """
    if generation.track_cover(track) is None:
        return None
    stamp = int(track.updated_at.timestamp()) if track.updated_at else 0
    return f"/api/tracks/{track.id}/artwork?thumbnail=1&v={stamp}"


def track_payload(session: Session, track: Track) -> dict:
    master = distribution.latest(session, track.id, "master")
    duration = float((master.technical if master else {}).get("duration") or 0)
    return {
        "id": track.id,
        "title": track.title,
        "artist": str((track.catalog or {}).get("artist") or ""),
        "duration": duration,
        "audio_url": listening_url(master),
        "offline_url": offline_url(master),
        "artwork_url": artwork_url(track),
    }


def payload(session: Session, collection: TrackCollection) -> dict:
    ordered = items(session, collection.id)
    tracks = [session.get(Track, item.track_id) for item in ordered]
    return {
        "id": collection.id,
        "title": collection.title,
        "description": collection.description,
        "cover_media_id": collection.cover_media_id,
        "revision": collection.revision,
        "tracks": [track_payload(session, track) for track in tracks if track],
    }
