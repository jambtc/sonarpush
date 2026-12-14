"""Execute claimed generation jobs; SQL state, not Celery results, is authoritative."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models import (
    Asset,
    AssetState,
    AuditEvent,
    Campaign,
    ContentDraft,
    GenerationDelivery,
    GenerationJob,
    JobState,
    TrackMedia,
)
from app.services import content_pipeline, process, vault
from app.services import generation as g


class Interrupted(RuntimeError):
    pass


# Errori consecutivi di rinnovo tollerati prima di considerare perso il
# contratto (SIP-0074). Tre battiti da 15 secondi fanno 45 secondi di cecita',
# ampiamente dentro i 300 del contratto predefinito.
HEARTBEAT_GLITCH_LIMIT = 3


# Tipi di lavoro che non esistono piu' nel prodotto (SIP-0042). Restano nello
# storico e possono trovarsi ancora in coda al momento del rilascio: vanno
# chiusi con un motivo leggibile, non fatti esplodere dentro il dispatcher.
RETIRED_KINDS = frozenset(
    {"render", "canvas", "photo_edit", "video_animate", "storyboard"}
)


class RetiredKind(RuntimeError):
    def __init__(self, kind: str) -> None:
        super().__init__(f"Lavorazione non piu' disponibile: {kind}.")


def mirror(session: Session, job: GenerationJob, state: JobState) -> None:
    if (
        job.kind
        in (
            "loudness",
            "normalize",
            "remaster_24bit",
            "mastering",
            "cover_adapt",
            "canvas_adapt",
            "stems",
            "eq_master",
            "mp3_export",
            "keyboard_export",
            "stem_midi",
            "stem_backing",
            "promo_video",
            "youtube_video",
            "music_analysis",
        )
        or job.kind in RETIRED_KINDS
    ):
        return
    if job.draft_id:
        # Only latest request controls the dashboard; late attempts remain history.
        latest = session.scalar(
            select(GenerationJob.id)
            .where(GenerationJob.draft_id == job.draft_id)
            .order_by(GenerationJob.id.desc())
            .limit(1)
        )
        if latest == job.id:
            draft = session.get(ContentDraft, job.draft_id)
            assert draft is not None
            draft.clip_state, draft.clip_error = state, job.error
    else:
        latest = session.scalar(
            select(GenerationJob.id)
            .where(
                GenerationJob.campaign_id == job.campaign_id, GenerationJob.kind == "copy"
            )
            .order_by(GenerationJob.id.desc())
            .limit(1)
        )
        if latest == job.id:
            campaign = session.get(Campaign, job.campaign_id)
            assert campaign is not None
            campaign.state = state


def claim(session: Session, job_id: int) -> str | None:
    g.vault_lock(session)
    job = session.scalar(
        select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
    )
    if not job or job.state != "queued":
        return None
    token = uuid.uuid4().hex
    job.token, job.state = token, "running"
    job.heartbeat_at, job.lease_until = g.now(), g.lease_deadline()
    job.phase = {
        "loudness": "Misurazione loudness",
        "normalize": "Normalizzazione master",
        "remaster_24bit": "Rimasterizzazione contenitore in corso",
        "mastering": "Masterizzazione di riferimento in corso",
        "cover_adapt": "Adattamento copertina in corso",
        "canvas_adapt": "Adattamento Canvas in corso",
        "stems": "Separazione stem in corso",
        "eq_master": "Equalizzazione in corso",
        "mp3_export": "Preparazione copia MP3",
        "keyboard_export": "Preparazione WAV per tastiere",
        "stem_midi": "Preparazione trascrizione MIDI",
        "stem_backing": "Preparazione base senza strumento",
        "promo_video": "Preparazione minivideo",
        "youtube_video": "Preparazione video YouTube",
        "music_analysis": "Analisi musicale locale",
    }.get(job.kind, "Generazione testi")
    mirror(session, job, JobState.RUNNING)
    session.commit()
    return token


class Guard:
    def __init__(self, factory, job_id: int, token: str):
        self.factory, self.job_id, self.token = factory, job_id, token
        self.stop = threading.Event()
        self.failed = threading.Event()
        self.thread = threading.Thread(target=self.heartbeat, daemon=True)

    def check(self) -> None:
        if self.failed.is_set():
            raise Interrupted("Job no longer active")
        with self.factory() as session:
            job = session.get(GenerationJob, self.job_id)
            if not job or job.token != self.token or job.state != "running":
                raise Interrupted("Job cancelled or reclaimed")
            if job.lease_until is None or job.lease_until <= g.now():
                raise Interrupted("Lease expired")
            if job.source_media_id:
                from app.services import track_archive

                if not track_archive.available(
                    session.get(TrackMedia, job.source_media_id)
                ):
                    raise Interrupted("Archived source unavailable")
            if job.source_id and not g.source_available(g.job_source(session, job)):
                raise Interrupted("Source unavailable")

    def heartbeat(self) -> None:
        """Rinnova il contratto, tollerando gli inciampi ma non le revoche.

        Prima qualunque eccezione fermava il battito per sempre (SIP-0074): una
        sola query inciampata — cosa che accade quando la macchina scambia
        memoria su disco — lasciava scadere il contratto e `recover` revocava un
        lavoro che stava riuscendo. Un'interruzione legittima continua a fermare
        il battito al primo colpo: quella non e' un inciampo.
        """
        glitches = 0
        while not self.stop.wait(get_settings().sp_generation_heartbeat_sec):
            try:
                self.check()
                with self.factory() as session:
                    job = session.scalar(
                        select(GenerationJob)
                        .where(GenerationJob.id == self.job_id)
                        .with_for_update()
                    )
                    # `job is None` qui e' una corsa con la cancellazione, non un
                    # errore da ritentare: la riga non torna piu'.
                    if job is None or job.token != self.token or job.state != "running":
                        return
                    job.heartbeat_at, job.lease_until = g.now(), g.lease_deadline()
                    session.commit()
            except Interrupted:
                self.failed.set()
                return
            except Exception:
                glitches += 1
                if glitches >= HEARTBEAT_GLITCH_LIMIT:
                    self.failed.set()
                    return
            else:
                # Contano gli errori di seguito: un lavoro lungo che inciampa in
                # momenti distanti non ha perso il database.
                glitches = 0


def execute(factory: sessionmaker[Session], job_id: int) -> None:
    with factory() as session:
        token = claim(session, job_id)
    if token is None:
        return
    guard = Guard(factory, job_id, token)
    directory = vault.job_directory(job_id, token)
    context = process.checkpoint.set(guard.check)
    workspace_context = vault.active_workspace.set(directory)
    guard.thread.start()
    try:
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job is not None
            kind = job.kind
        if kind == "copy":
            run_copy(factory, job_id, token, guard)
        elif kind == "loudness":
            from app.services import loudness

            loudness.execute_analysis(factory, job_id, token, guard)
        elif kind == "normalize":
            from app.services import loudness

            loudness.execute_normalization(factory, job_id, token, guard, directory)
        elif kind == "remaster_24bit":
            from app.services import loudness

            loudness.execute_remaster_container(factory, job_id, token, guard, directory)
        elif kind == "mastering":
            from app.services import mastering

            mastering.execute(factory, job_id, token, guard, directory)
        elif kind == "canvas_adapt":
            from app.services import canvas_adapt

            canvas_adapt.execute(factory, job_id, token, guard, directory)
        elif kind == "cover_adapt":
            from app.services import cover_adapt

            cover_adapt.execute(factory, job_id, token, guard, directory)
        elif kind == "stems":
            from app.services import stems

            stems.execute(factory, job_id, token, guard, directory)
        elif kind == "stem_backing":
            from app.services import stem_backing_jobs

            stem_backing_jobs.execute(factory, job_id, token, guard, directory)
        elif kind == "eq_master":
            from app.services import eq_mastering

            eq_mastering.execute(factory, job_id, token, guard, directory)
        elif kind in ("mp3_export", "keyboard_export"):
            from app.services import mp3_export

            mp3_export.execute(factory, job_id, token, guard, directory)
        elif kind == "stem_midi":
            from app.services import stem_midi

            stem_midi.execute(factory, job_id, token, guard, directory)
        elif kind in ("promo_video", "youtube_video"):
            from app.services import promo_video

            promo_video.execute(factory, job_id, token, guard, directory)
        elif kind == "music_analysis":
            from app.services import music_analysis

            music_analysis.execute(factory, job_id, token, guard)
        elif kind in RETIRED_KINDS:
            raise RetiredKind(kind)
        else:
            raise ValueError("Tipo di job non supportato.")
    except Exception as exc:
        with factory() as session:
            g.vault_lock(session)
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
            )
            if (
                job
                and job.token == token
                and job.state in ("running", "cancel_requested")
            ):
                cancelled = (
                    isinstance(exc, Interrupted) or job.state == "cancel_requested"
                )
                job.state = "cancelled" if cancelled else "failed"
                job.error = (
                    "Lavorazione annullata o materiali non piu' disponibili."
                    if cancelled
                    else "Lavorazione fallita. Riprova o verifica i materiali."
                )
                job.phase = "Annullato" if cancelled else "Fallito"
                job.payload = {
                    **job.payload,
                    "elapsed_seconds": max(
                        0, int((g.now() - job.created_at).total_seconds())
                    ),
                }
                if job.output_id:
                    asset = session.get(Asset, job.output_id)
                    assert asset is not None
                    vault.destroy(asset.storage_path)
                    asset.storage_path, asset.state, asset.purged_at = (
                        None,
                        AssetState.PURGED,
                        g.now(),
                    )
                mirror(session, job, JobState.CANCELLED if cancelled else JobState.FAILED)
                session.add(
                    AuditEvent(
                        kind=f"generation.{job.state}",
                        subject=f"job:{job.id}",
                        detail=type(exc).__name__,
                    )
                )
                session.commit()
    finally:
        guard.stop.set()
        guard.thread.join(timeout=5)
        process.checkpoint.reset(context)
        vault.active_workspace.reset(workspace_context)
        vault.remove_job_directory(directory)


def run_copy(factory, job_id: int, token: str, guard: Guard) -> None:
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        # Drafts stay uncommitted until cancellation and ownership are checked.
        content_pipeline.generate_drafts(session, job.campaign_id, snapshot=job.payload)
        guard.check()
        g.vault_lock(session)
        session.refresh(job, with_for_update=True)
        if job.token != token or job.state != "running":
            raise Interrupted()
        for draft in session.query(ContentDraft).filter_by(campaign_id=job.campaign_id):
            g.revision_for(session, draft)
        job.state, job.phase = "succeeded", "Testi pronti"
        mirror(session, job, JobState.DONE)
        session.commit()


def recover(session: Session) -> int:
    """Expire lost attempts, retain history, and re-deliver unclaimed outbox rows."""
    g.vault_lock(session)
    jobs = session.scalars(
        select(GenerationJob)
        .where(GenerationJob.state.in_(g.ACTIVE))
        .with_for_update(skip_locked=True)
    ).all()
    count = 0
    for job in jobs:
        expired = job.state == "running" and (
            job.lease_until is None or job.lease_until <= g.now()
        )
        if job.state == "cancel_requested" or expired:
            job.state = "cancelled" if job.state == "cancel_requested" else "failed"
            job.phase = "Annullato" if job.state == "cancelled" else "Interrotto"
            job.error = "Lavorazione interrotta. Puoi riprovare dalla campagna."
            if job.output_id:
                asset = session.get(Asset, job.output_id)
                assert asset is not None
                vault.destroy(asset.storage_path)
                asset.storage_path, asset.state, asset.purged_at = (
                    None,
                    AssetState.PURGED,
                    g.now(),
                )
            mirror(
                session,
                job,
                JobState.CANCELLED if job.state == "cancelled" else JobState.FAILED,
            )
            session.add(AuditEvent(kind="generation.recovered", subject=f"job:{job.id}"))
            count += 1
        elif job.state == "queued":
            delivery = session.scalar(
                select(GenerationDelivery).where(GenerationDelivery.job_id == job.id)
            )
            if (
                delivery
                and delivery.delivered_at
                and delivery.delivered_at < g.now() - timedelta(seconds=30)
            ):
                delivery.delivered_at = None
    session.commit()
    return count


def sweep_job_directories(session: Session) -> int:
    g.vault_lock(session)
    live = {
        f"job-{j.id}-{j.token}"
        for j in session.scalars(
            select(GenerationJob).where(
                GenerationJob.state == "running", GenerationJob.lease_until > g.now()
            )
        )
    }
    count = 0
    for directory in vault.staging_root().glob("job-*"):
        if directory.is_dir() and directory.name not in live:
            vault.remove_job_directory(directory)
            count += 1
    session.commit()
    return count
