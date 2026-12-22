"""Persistent generation requests and versioned editorial decisions (SIP-0017)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session, object_session

from app.config import get_settings
from app.models import (
    Asset,
    AssetState,
    AuditEvent,
    Campaign,
    ContentDraft,
    DraftRevision,
    GenerationDelivery,
    GenerationJob,
    JobState,
    Track,
    TrackMedia,
)

ACTIVE = ("queued", "running", "cancel_requested")


class GenerationError(ValueError):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def available(asset: Asset | None) -> bool:
    return bool(
        asset
        and asset.state in (AssetState.UPLOADED, AssetState.CONSUMED)
        and asset.expires_at > now()
        and asset.storage_path
        and Path(asset.storage_path).is_file()
    )


def vault_lock(session: Session) -> None:
    # Shared by finalization, purge, and orphan reconciliation; transaction scoped.
    session.execute(text("SELECT pg_advisory_xact_lock(170017)"))


def touch(session: Session, *track_ids: int | None) -> None:
    """Bump Track.updated_at for homepage ordering (SIP-0023).

    Called explicitly at each catalog/archive/distribution mutation: those
    write related rows, not the tracks row itself, so the ORM's own
    `onupdate` never fires for them.
    """
    ids = {t for t in track_ids if t is not None}
    if ids:
        session.execute(update(Track).where(Track.id.in_(ids)).values(updated_at=now()))


def material_campaign(session: Session, track_id: int) -> Campaign:
    """Catch-all campaign archive-only jobs (Canvas, loudness, photo edit) attach to."""
    campaign = session.scalar(
        select(Campaign)
        .where(Campaign.track_id == track_id)
        .order_by(Campaign.id)
        .limit(1)
    )
    if campaign is None:
        campaign = Campaign(
            track_id=track_id, name="Materiali del brano", state=JobState.DONE
        )
        session.add(campaign)
        session.flush()
    return campaign


def content_payload(draft: ContentDraft) -> dict:
    return {
        "hook": draft.hook,
        "caption": draft.caption,
        "hashtags": draft.hashtags,
        "platform": draft.platform.value if draft.platform else None,
        "hook_position": draft.hook_position.value,
    }


def revision_for(session: Session, draft: ContentDraft) -> DraftRevision:
    session.flush()
    revision = session.scalar(
        select(DraftRevision).where(
            DraftRevision.draft_id == draft.id, DraftRevision.number == draft.revision
        )
    )
    if revision is None:
        revision = DraftRevision(
            draft_id=draft.id, number=draft.revision, payload=content_payload(draft)
        )
        session.add(revision)
        session.flush()
    return revision


def edit(session: Session, draft: ContentDraft, values: dict) -> None:
    if not any(getattr(draft, k) != v for k, v in values.items()):
        return
    revision_for(session, draft)
    for key, value in values.items():
        setattr(draft, key, value)
    draft.revision += 1
    draft.approved = False
    revision_for(session, draft)


def track_cover(track: Track) -> str | None:
    """Ultima versione ancora disponibile, non la piu' recente in assoluto:

    una versione eliminata non deve far credere che la copertina sia
    sparita quando una precedente e' ancora archiviata e valida.
    """
    from app.services import track_archive

    session = object_session(track)
    if session:
        # Una scelta esplicita (SIP-0027) vince su qualunque altra versione:
        # una proposta di adattamento non diventa "la" copertina da sola.
        if track.selected_cover_media_id:
            selected = session.get(TrackMedia, track.selected_cover_media_id)
            if selected and track_archive.available(selected):
                return str(track_archive.media_path(selected))
        covers = session.scalars(
            select(TrackMedia)
            .where(TrackMedia.track_id == track.id, TrackMedia.role == "cover")
            .order_by(TrackMedia.version.desc())
        )
        for cover in covers:
            if track_archive.available(cover):
                return str(track_archive.media_path(cover))
    return track.artwork_path


def job_source(session: Session, job: GenerationJob) -> Asset | TrackMedia | None:
    if job.source_media_id:
        return session.get(TrackMedia, job.source_media_id)
    return session.get(Asset, job.source_id) if job.source_id else None


def source_available(source: Asset | TrackMedia | None) -> bool:
    from app.services import track_archive

    return (
        track_archive.available(source)
        if isinstance(source, TrackMedia)
        else available(source)
    )


def enqueue(session: Session, campaign: Campaign) -> GenerationJob:
    """Accoda la generazione dei testi della campagna.

    Il rendering della clip e' uscito dal prodotto (SIP-0042): resta un solo
    tipo di lavoro, e non serve piu' distinguere il caso con bozza.
    """
    vault_lock(session)
    session.refresh(campaign, with_for_update=True)
    session.refresh(campaign.track)
    payload: dict = {
        "title": campaign.track.title,
        "brief": campaign.brief,
        "smartlink": campaign.track.smartlink_url or get_settings().sp_smartlink_url,
        "spotify_id": campaign.track.spotify_ref_id,
        "spotify_type": campaign.track.spotify_ref_type,
        "language": get_settings().sp_content_language,
        "variants": get_settings().sp_content_variants,
    }
    key = digest(["copy", campaign.id, payload])
    job = session.scalar(
        select(GenerationJob).where(GenerationJob.key == key).with_for_update()
    )
    if job:
        if job.state in ACTIVE or job.state == "succeeded":
            return job
        # Retain each attempt as a separate row, linked by request key.
        attempt = (
            session.query(GenerationJob)
            .filter(GenerationJob.payload["request_key"].as_string() == key)
            .count()
            + 1
        )
        existing = session.scalar(
            select(GenerationJob)
            .where(
                GenerationJob.payload["request_key"].as_string() == key,
                GenerationJob.state.in_((*ACTIVE, "succeeded")),
            )
            .order_by(GenerationJob.id.desc())
        )
        if existing:
            return existing
    else:
        attempt = 1
    payload["request_key"] = key
    job = GenerationJob(
        campaign_id=campaign.id,
        kind="copy",
        payload=payload,
        key=key if attempt == 1 else digest([key, attempt]),
        attempt=attempt,
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    campaign.state = JobState.PENDING
    session.add(AuditEvent(kind="generation.queued", subject=f"job:{job.id}"))
    session.flush()
    return job


def cancel(session: Session, job: GenerationJob) -> None:
    session.refresh(job, with_for_update=True)
    if job.state in ("queued", "running"):
        job.state = "cancel_requested"
        job.phase = "Annullamento richiesto"
        session.add(
            AuditEvent(kind="generation.cancel_requested", subject=f"job:{job.id}")
        )


def _output_available(job: GenerationJob) -> bool:
    """Se il risultato di una lavorazione a scadenza esiste ancora.

    La copia MP3 scade e viene rimossa: senza saperlo, la scheda continuava a
    offrirne lo scaricamento e il browser salvava il messaggio d'errore come
    se fosse la copia.
    """
    if not job.output_id:
        return False
    session = object_session(job)
    if session is None:
        return False
    return available(session.get(Asset, job.output_id))


def last_failure(jobs: list[dict], kinds: tuple[str, ...]) -> dict | None:
    """The latest job of these kinds, only if it failed (SIP-0097).

    `jobs` comes newest first. A newer job of the same kinds, running or
    done, means the failure is behind us; a cancellation is not a failure.
    """
    latest = next((job for job in jobs if job["kind"] in kinds), None)
    return latest if latest and latest["state"] == "failed" else None


def job_payload(job: GenerationJob) -> dict:
    elapsed = job.payload.get("elapsed_seconds")
    if elapsed is None and job.created_at is not None:
        elapsed = max(0, int((now() - job.created_at).total_seconds()))
    return {
        "id": job.id,
        "kind": job.kind,
        "state": job.state,
        "phase": job.phase,
        "attempt": job.attempt,
        "draft_id": job.draft_id,
        "source_media_id": job.source_media_id,
        "run_id": job.payload.get("run_id") if job.kind == "stem_backing" else None,
        "target": job.payload.get("target") if job.kind == "stem_backing" else None,
        "bits": job.payload.get("bits", 24) if job.kind == "stem_backing" else None,
        "speed_percent": job.payload.get("speed_percent", 100)
        if job.kind == "stem_backing"
        else None,
        "output_media_id": job.output_media_id,
        # La copia MP3 non e' una versione d'archivio ma un asset a scadenza:
        # il suo risultato vive qui, non in output_media_id (SIP-0034).
        "output_id": job.output_id,
        # ...e scadendo sparisce. Senza saperlo, la scheda continuava a
        # offrire lo scaricamento di un file che non c'e' piu', e il browser
        # salvava il messaggio d'errore come se fosse la copia.
        "output_available": _output_available(job),
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "elapsed_seconds": elapsed,
        "progress": (
            int(job.payload.get("progress_percent", 0))
            if job.kind
            in (
                "stems",
                "cover_adapt",
                "canvas_adapt",
                "mp3_export",
                "keyboard_export",
                "stem_midi",
                "stem_backing",
                "promo_video",
                "youtube_video",
                "music_analysis",
            )
            else None
        ),
    }


def lease_deadline() -> datetime:
    return now() + timedelta(seconds=get_settings().sp_generation_lease_sec)
