"""Task asincroni.

Lo scheletro implementa per intero il ciclo di vita del vault (SIP-0005), che
e' il vincolo di sicurezza del progetto, piu' i task di generazione.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    Asset,
    AssetState,
    AuditEvent,
    Campaign,
    GenerationDelivery,
    GenerationJob,
)
from app.services import generation, generation_runner, track_archive, vault
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)

# Oltre questa eta' un file di staging non appartiene piu' a nessuna richiesta.
STAGING_MAX_AGE_SECONDS = 3600


def _audit(session, kind: str, subject: str, detail: str | None = None) -> None:
    session.add(AuditEvent(kind=kind, subject=subject, detail=detail))


@celery_app.task(name="app.workers.tasks.purge_asset")
def purge_asset(asset_id: int, reason: str = "completed") -> bool:
    """Distrugge il file di un asset e ne aggiorna lo stato.

    La riga resta: serve a dimostrare quando il file e' stato distrutto.
    """
    with SessionLocal() as session:
        generation.vault_lock(session)
        asset = session.get(Asset, asset_id)
        if asset is None:
            log.warning("purge_asset: asset %s inesistente", asset_id)
            return False

        if asset.state is AssetState.PURGED:
            return True

        vault.destroy(asset.storage_path)

        asset.storage_path = None
        asset.state = AssetState.PURGED
        asset.purged_at = datetime.now(UTC)
        _audit(session, "asset.purged", f"asset:{asset_id}", reason)
        session.commit()

    log.info("asset %s distrutto (%s)", asset_id, reason)
    return True


@celery_app.task(name="app.workers.tasks.maybe_purge_asset")
def maybe_purge_asset(asset_id: int) -> bool:
    """Distrugge l'asset solo se nessun job lo sta ancora usando.

    Un asset puo' alimentare piu' lavorazioni: distruggerlo alla prima che
    finisce farebbe fallire le altre.
    """
    settings = get_settings()
    if not settings.sp_vault_delete_on_complete:
        return False

    with SessionLocal() as session:
        pending = (
            session.query(GenerationJob)
            .filter(
                (
                    (GenerationJob.source_id == asset_id)
                    | (GenerationJob.output_id == asset_id)
                ),
                GenerationJob.state.in_(generation.ACTIVE),
            )
            .count()
        )
        if pending:
            log.info("asset %s ancora in uso da %s job", asset_id, pending)
            return False

    return bool(purge_asset(asset_id, reason="all-jobs-finished"))


@celery_app.task(name="app.workers.tasks.sweep_vault")
def sweep_vault() -> dict[str, int]:
    """Purga gli asset scaduti e i file orfani rimasti sul volume."""
    now = datetime.now(UTC)
    purged = 0

    with SessionLocal() as session:
        expired = (
            session.query(Asset)
            .filter(
                Asset.state != AssetState.PURGED,
                Asset.expires_at <= now,
            )
            .all()
        )
        expired_ids = [asset.id for asset in expired]

        known_paths = {
            asset.storage_path
            for asset in session.query(Asset).filter(Asset.storage_path.isnot(None)).all()
        }

    for asset_id in expired_ids:
        purge_asset(asset_id, reason="ttl-expired")
        purged += 1

    # File nel vault senza riga corrispondente: upload interrotti, rollback a
    # meta' strada, residui di un container ucciso. Nessuno li reclamera' mai.
    orphans = 0
    with SessionLocal() as session:
        generation.vault_lock(session)
        # Re-read under the same lock used by output finalization.
        known_paths = set(
            session.scalars(
                select(Asset.storage_path).where(Asset.storage_path.isnot(None))
            )
        )
        for path in vault.orphan_files():
            if str(path) not in known_paths:
                vault.destroy(path)
                orphans += 1
        session.commit()
    with SessionLocal() as session:
        generation_runner.recover(session)
        generation_runner.sweep_job_directories(session)

    # Residui del parser multipart lasciati indietro da un processo morto a
    # meta' richiesta. Un'ora e' molto oltre la durata di qualsiasi upload.
    staged = 0
    for path in vault.stale_staging_files(STAGING_MAX_AGE_SECONDS):
        vault.destroy(path)
        staged += 1

    staged += vault.prune_staging_dirs(STAGING_MAX_AGE_SECONDS)

    with SessionLocal() as session:
        videos = track_archive.purge_expired_generated_videos(session)
        session.commit()

    if purged or orphans or staged or videos:
        with SessionLocal() as session:
            _audit(
                session,
                "vault.swept",
                "vault",
                f"expired={purged} orphans={orphans} staged={staged} videos={videos}",
            )
            session.commit()

    return {"expired": purged, "orphans": orphans, "staged": staged, "videos": videos}


@celery_app.task(name="app.workers.tasks.purge_audit")
def purge_audit() -> dict:
    """Applica la conservazione dell'audit (SIP-0055)."""
    from app.services import audit_retention

    with SessionLocal() as session:
        result = audit_retention.purge(session)
        session.commit()
    return result


@celery_app.task(name="app.workers.tasks.prepare_listening_copies")
def prepare_listening_copies() -> dict[str, int]:
    """Copie d'ascolto dei master attivi sempre pronte (SIP-0086)."""
    from app.services import audio_preview

    with SessionLocal() as session:
        return audio_preview.prepare_listening_copies(session)


@celery_app.task(name="app.workers.tasks.generate_campaign_content")
def generate_campaign_content(campaign_id: int) -> int:
    """Legacy adapter: persist an idempotent request before executing."""
    with SessionLocal() as session:
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return 0
        job = generation.enqueue(session, campaign)
        job_id = job.id
        session.commit()
    generation_runner.execute(SessionLocal, job_id)
    return job_id


@celery_app.task(name="app.workers.tasks.execute_generation")
def execute_generation(job_id: int) -> None:
    generation_runner.execute(SessionLocal, job_id)


@celery_app.task(name="app.workers.tasks.dispatch_generation")
def dispatch_generation() -> int:
    with SessionLocal() as session:
        generation_runner.recover(session)
        generation_runner.sweep_job_directories(session)
    delivered = 0
    with SessionLocal() as session:
        entries = session.scalars(
            select(GenerationDelivery)
            .where(GenerationDelivery.delivered_at.is_(None))
            .with_for_update(skip_locked=True)
            .limit(50)
        ).all()
        for entry in entries:
            job = session.get(GenerationJob, entry.job_id)
            if job is not None and job.state == "queued":
                # If publication fails, rollback keeps the outbox pending.
                execute_generation.apply_async(args=[entry.job_id], retry=False)
                delivered += 1
            entry.delivered_at = generation.now()
        session.commit()
    return delivered


# Qui vivevano quattro task mai implementati (pubblicazione social, scoperta
# curatori, invio outreach, ingest metriche Spotify). I rispettivi SIP-0009,
# SIP-0010 e SIP-0011 sono stati chiusi il 2026-09-17: le prime due funzioni
# non si faranno (la pubblicazione resta manuale, vedi SIP-0037), le altre due
# non sono realizzabili perche' l'API non espone i dati necessari.
#
# Erano schedulati in beat e sollevavano NotImplementedError a ogni tick.
