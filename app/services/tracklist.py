"""Homepage: work status distinct from distribution status (SIP-0023).

`closed_at` tracks whether the author still has something to do on this
track. A published release can stay open for missing codes, Canvas or
promotion; it is never closed as a side effect of a render or a release date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    Campaign,
    CatalogIdentifier,
    ContentDraft,
    GenerationJob,
    Release,
    ReleaseTrack,
    Track,
    TrackMedia,
)
from app.services import distribution as d
from app.services import generation as g
from app.web import translate

PAGE_SIZES = (10, 25, 50)
VIEWS = ("aperti", "tutti", "conclusi")
# Tracks on each side of the open one that the lock screen can skip to.
QUEUE_REACH = 10

# Data effettiva se il brano e' gia' uscito, altrimenti quella prevista; il
# piu' recente tra le release del brano se ne ha piu' di una (es. singolo poi
# incluso in un album). ISO 8601 nel JSON, l'ordine lessicografico coincide
# con quello cronologico. Nessuna release/data: subquery NULL, e Postgres la
# mette per prima in ordine decrescente — un brano senza data di
# pubblicazione va in cima, come richiesto dall'autore.
_RELEASE_DATE = (
    select(
        func.max(
            func.coalesce(
                Release.data["actual_date"].as_string(),
                Release.data["planned_date"].as_string(),
            )
        )
    )
    .select_from(Release)
    .join(ReleaseTrack, ReleaseTrack.release_id == Release.id)
    .where(ReleaseTrack.track_id == Track.id)
    .correlate(Track)
    .scalar_subquery()
)

SORT_FIELDS = {
    "release_date": _RELEASE_DATE,
    "updated_at": Track.updated_at,
    "title": Track.title,
}

STATUS_LABELS = {
    "draft": "In preparazione",
    "ready": "Pronto alla consegna",
    "submitted": "Consegnato",
    "processing": "In elaborazione",
    "published": "Pubblicato",
    "needs_correction": "Da correggere",
}

NEXT_ACTION = {
    "draft": "Completare dati e file",
    "ready": "Pacchetto pronto per la consegna",
    "submitted": "In attesa di elaborazione",
    "processing": "In attesa di pubblicazione",
    "published": "Verificare Canvas e identificativi",
    "needs_correction": "Correggere e ripreparare",
}


class TrackListError(ValueError):
    pass


@dataclass
class Row:
    track: Track
    releases: list[Release]
    states: list[str]
    missing: int | None
    identifiers: int
    next_action: str
    next_href: str
    progress: int
    has_cover: bool
    promotion_ready: bool


def _progress(releases: list[Release], missing: int | None) -> int:
    if not releases:
        return 20
    state = releases[-1].state
    if state == "draft":
        return max(30, 70 - min(missing or 0, 4) * 10)
    return {
        "ready": 75,
        "submitted": 84,
        "processing": 90,
        "published": 100,
        "needs_correction": 60,
    }.get(state, 30)


def _next_href(
    track_id: int, releases: list[Release], identifiers: int, promotion_ready: bool
) -> str:
    if releases and releases[-1].state == "published" and not identifiers:
        return f"/brani/{track_id}#identificativi"
    if releases and releases[-1].state == "published" and identifiers:
        return (
            f"/brani/{track_id}#concludi"
            if promotion_ready
            else f"/brani/{track_id}#promozione"
        )
    return f"/brani/{track_id}#release"


def _next_action(
    releases: list[Release], missing: int | None, identifiers: int, promotion_ready: bool
) -> str:
    if not releases:
        return "Creare una release"
    # Uno stesso brano puo' uscire prima come singolo e poi in un album. La
    # scritta generica "Vedi dettaglio release" nascondeva lo stato utile e
    # faceva sembrare incompleto anche un pacchetto gia' approvato. La release
    # piu' recente rappresenta il lavoro corrente; tutte restano nei badge e
    # nel dettaglio.
    state = releases[-1].state
    if state == "draft" and missing:
        plural = "elemento" if missing == 1 else "elementi"
        return f"Completare {missing} {plural} mancanti"
    if state == "published" and identifiers:
        return (
            "Lavorazione pronta da concludere"
            if promotion_ready
            else "Preparare promozione"
        )
    return NEXT_ACTION.get(state, "Vedi dettaglio release")


def _promotion_ready(session: Session, track_id: int) -> bool:
    drafts = session.scalars(
        select(ContentDraft)
        .join(Campaign, Campaign.id == ContentDraft.campaign_id)
        .where(Campaign.track_id == track_id)
    )
    if any(
        (draft.hook or "").strip()
        or (draft.caption or "").strip()
        or (draft.hashtags or "").strip()
        for draft in drafts
    ):
        return True
    videos = session.scalars(
        select(TrackMedia).where(
            TrackMedia.track_id == track_id,
            TrackMedia.role == "video",
            TrackMedia.storage_path.is_not(None),
            TrackMedia.deleted_at.is_(None),
        )
    )
    if any(
        any(key in (media.technical or {}) for key in ("promo_video", "youtube_video"))
        for media in videos
    ):
        return True
    return (
        session.scalar(
            select(GenerationJob.id)
            .join(Campaign)
            .where(
                Campaign.track_id == track_id,
                GenerationJob.kind.in_(("promo_video", "youtube_video")),
                GenerationJob.state == "succeeded",
                GenerationJob.output_media_id.is_not(None),
            )
            .limit(1)
        )
        is not None
    )


def missing_codes(session: Session, track: Track, release_id: int | None) -> list[str]:
    """Required post-publication identifiers, scoped to the selected release."""
    rows = list(
        session.scalars(
            select(CatalogIdentifier).where(
                CatalogIdentifier.status == "accepted",
                or_(
                    CatalogIdentifier.track_id == track.id,
                    CatalogIdentifier.release_id == (release_id or 0),
                ),
            )
        )
    )
    track_kinds = {
        row.kind for row in rows if row.track_id == track.id and row.value.strip()
    }
    has_upc = any(
        row.release_id == release_id and row.kind == "upc" and row.value.strip()
        for row in rows
        if row.release_id is not None
    )
    checks = (
        ("ISRC", "isrc" in track_kinds),
        ("UPC/EAN", has_upc),
        (
            "Link Spotify della traccia",
            "spotify_track" in track_kinds
            or bool(track.spotify_ref_type == "track" and track.spotify_ref_id),
        ),
        ("Distributore", bool((track.catalog.get("distributor") or "").strip())),
    )
    return [label for label, ready in checks if not ready]


def row_info(session: Session, track: Track) -> Row:
    releases = list(
        session.scalars(
            select(Release)
            .join(ReleaseTrack, ReleaseTrack.release_id == Release.id)
            .where(ReleaseTrack.track_id == track.id)
            .order_by(Release.id)
        )
    )
    missing = None
    if releases:
        snap = d.snapshot(session, releases[-1])
        missing = len(snap["missing_delivery"]) + len(snap["missing_materials"])
    identifiers = (
        session.scalar(
            select(func.count(CatalogIdentifier.id)).where(
                CatalogIdentifier.track_id == track.id,
                CatalogIdentifier.status == "accepted",
            )
        )
        or 0
    )
    states = sorted({r.state for r in releases})
    codes_ready = not missing_codes(session, track, releases[-1].id if releases else None)
    promotion_ready = _promotion_ready(session, track.id)
    if not releases and not (track.catalog.get("artist") or "").strip():
        action = translate("Set the artist")
        href = f"/brani/{track.id}#dati"
    else:
        action = _next_action(releases, missing, int(codes_ready), promotion_ready)
        href = _next_href(track.id, releases, int(codes_ready), promotion_ready)
    return Row(
        track=track,
        releases=releases,
        states=states,
        missing=missing,
        identifiers=identifiers,
        next_action="Lavorazione conclusa" if track.closed_at else action,
        next_href=href,
        progress=_progress(releases, missing),
        # Non il solo Track.artwork_path: una copertina caricata
        # nell'archivio persistente (tab Copertina) non passa piu' da li'.
        has_cover=g.track_cover(track) is not None,
        promotion_ready=promotion_ready,
    )


def summary(session: Session) -> dict[str, int]:
    open_count = (
        session.scalar(select(func.count(Track.id)).where(Track.closed_at.is_(None))) or 0
    )
    # Same tracks as the "ready" filter it links to: open ones only. A
    # concluded track with a ready release is not work waiting for delivery.
    ready_count = (
        session.scalar(
            select(func.count(func.distinct(ReleaseTrack.track_id)))
            .join(Release, Release.id == ReleaseTrack.release_id)
            .join(Track, Track.id == ReleaseTrack.track_id)
            .where(Release.state == "ready", Track.closed_at.is_(None))
        )
        or 0
    )
    generation_count = (
        session.scalar(
            select(func.count(GenerationJob.id)).where(GenerationJob.state.in_(g.ACTIVE))
        )
        or 0
    )
    return {
        "open": int(open_count),
        "ready": int(ready_count),
        "active_jobs": int(generation_count),
    }


def paginate(
    session: Session,
    *,
    view: str = "aperti",
    q: str = "",
    status: str | None = None,
    sort: str = "release_date",
    order: str = "desc",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    view = view if view in VIEWS else "aperti"
    sort = sort if sort in SORT_FIELDS else "release_date"
    order = "asc" if order == "asc" else "desc"
    page_size = page_size if page_size in PAGE_SIZES else 25
    page = max(page, 1)
    q = q.strip()[:255]
    status = status if status in STATUS_LABELS else None

    query = select(Track)
    if view == "aperti":
        query = query.where(Track.closed_at.is_(None))
    elif view == "conclusi":
        query = query.where(Track.closed_at.is_not(None))

    if q:
        pattern = f"%{q}%"
        ident_match = select(CatalogIdentifier.id).where(
            CatalogIdentifier.track_id == Track.id, CatalogIdentifier.value.ilike(pattern)
        )
        query = query.where(
            or_(
                Track.title.ilike(pattern),
                Track.catalog["artist"].as_string().ilike(pattern),
                ident_match.exists(),
            )
        )

    if status:
        status_match = (
            select(ReleaseTrack.id)
            .join(Release, Release.id == ReleaseTrack.release_id)
            .where(ReleaseTrack.track_id == Track.id, Release.state == status)
        )
        query = query.where(status_match.exists())

    total = (
        session.scalar(
            select(func.count()).select_from(query.with_only_columns(Track.id).subquery())
        )
        or 0
    )
    pages = max(-(-total // page_size), 1)
    page = min(page, pages)

    order_by = SORT_FIELDS[sort]
    ordering = order_by.asc() if order == "asc" else order_by.desc()
    tracks = session.scalars(
        query.order_by(ordering, Track.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return {
        "rows": [row_info(session, t) for t in tracks],
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": page_size,
        "view": view,
        "q": q,
        "status": status,
        "sort": sort,
        "order": order,
    }


def queue_around(session: Session, track: Track) -> list[Track]:
    """The track and its neighbours, in the order of the default list.

    Previous and next on the lock screen follow the list the author opens
    first: open tracks by release date. A closed track uses every track.
    """
    query = select(Track)
    if track.closed_at is None:
        query = query.where(Track.closed_at.is_(None))
    ids = list(
        session.scalars(
            query.with_only_columns(Track.id).order_by(
                SORT_FIELDS["release_date"].desc(), Track.id.desc()
            )
        )
    )
    if track.id not in ids:
        return [track]
    at = ids.index(track.id)
    window = ids[max(0, at - QUEUE_REACH) : at + QUEUE_REACH + 1]
    by_id = {
        row.id: row for row in session.scalars(select(Track).where(Track.id.in_(window)))
    }
    return [by_id[track_id] for track_id in window if track_id in by_id]


def active_jobs(session: Session, track_id: int) -> dict:
    generation_ids = list(
        session.scalars(
            select(GenerationJob.id)
            .join(Campaign, Campaign.id == GenerationJob.campaign_id)
            .where(Campaign.track_id == track_id, GenerationJob.state.in_(g.ACTIVE))
        )
    )
    return {"generation": generation_ids}


def _guard_version(track: Track, expected_updated_at: datetime) -> None:
    if track.updated_at != expected_updated_at:
        raise TrackListError("Il brano e' cambiato: ricarica la pagina e riprova.")


def conclude(
    session: Session,
    track: Track,
    user_id: int,
    reason: str,
    expected_updated_at: datetime,
) -> None:
    g.vault_lock(session)
    session.refresh(track, with_for_update=True)
    _guard_version(track, expected_updated_at)
    if track.closed_at:
        return
    active = active_jobs(session, track.id)
    if active["generation"]:
        raise TrackListError(
            "Lavorazioni attive su questo brano: annulla o attendi la fine "
            "prima di concludere."
        )
    track.closed_at = g.now()
    track.closed_by = user_id
    track.close_reason = reason or None
    session.add(
        AuditEvent(
            kind="track.closed",
            subject=f"track:{track.id}",
            detail=f"user={user_id} reason={reason or '-'}",
        )
    )


def reopen(
    session: Session, track: Track, user_id: int, expected_updated_at: datetime
) -> None:
    g.vault_lock(session)
    session.refresh(track, with_for_update=True)
    _guard_version(track, expected_updated_at)
    if not track.closed_at:
        return
    track.closed_at, track.closed_by, track.close_reason = None, None, None
    session.add(
        AuditEvent(
            kind="track.reopened", subject=f"track:{track.id}", detail=f"user={user_id}"
        )
    )
