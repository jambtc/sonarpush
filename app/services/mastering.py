"""Masterizzazione di riferimento per master auto-prodotti (SIP-0025).

Distinta da SIP-0024: quella normalizza solo il loudness, questa applica un
vero mastering (EQ, dinamica, larghezza stereo) confrontando il master con un
brano di riferimento scelto dall'autore. Il riferimento vive solo nel vault
effimero: non entra mai nell'archivio persistente, non compare in nessun
pacchetto di consegna, e viene distrutto subito dopo il job, a prescindere
dall'esito.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent, GenerationDelivery, GenerationJob, TrackMedia
from app.services import generation as g
from app.services import loudness, master_metrics, vault
from app.services import track_archive as archive


class MasteringError(ValueError):
    pass


def enabled() -> bool:
    return get_settings().sp_mastering_enabled


def enqueue(
    session: Session,
    media: TrackMedia,
    user_id: int,
    reference_stream,
    reference_filename: str,
) -> GenerationJob:
    if not enabled():
        raise MasteringError("Masterizzazione di riferimento non abilitata.")
    if media.role != "master" or not archive.available(media):
        raise MasteringError("Selezionare una versione master disponibile.")

    settings = get_settings()
    stored = vault.store(reference_stream, reference_filename)
    try:
        max_bytes = settings.sp_mastering_reference_max_mb * 1024 * 1024
        if stored.size_bytes > max_bytes:
            raise MasteringError(
                f"Riferimento oltre il limite di "
                f"{settings.sp_mastering_reference_max_mb} MB."
            )
        try:
            archive.inspect(stored.path, "master")
        except archive.ArchiveError as exc:
            raise MasteringError(f"Riferimento non valido: {exc}") from exc
    except Exception:
        vault.destroy(stored.path)
        raise

    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "master" or not archive.available(media):
        vault.destroy(stored.path)
        raise MasteringError("Selezionare una versione master disponibile.")

    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="mastering",
        key=g.digest(["mastering", media.id, media.sha256, stored.sha256]),
        payload={
            "reference_vault_path": str(stored.path),
            "reference_sha256": stored.sha256,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=1))
    session.add(AuditEvent(kind="master.mastering_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if source is None or not archive.available(source):
            raise MasteringError("Master di partenza non più disponibile.")
        source_path = archive.media_path(source)
        reference_path = Path(job.payload["reference_vault_path"])
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        filename = f"{Path(source.original_filename).stem}-masterizzato.wav"

    try:
        if not reference_path.is_file():
            raise MasteringError("Riferimento non più disponibile nel vault.")

        import matchering as mg

        raw = directory / "mastered-raw.wav"
        mg.process(
            target=str(source_path),
            reference=str(reference_path),
            results=[mg.pcm24(str(raw))],
        )
        if not raw.is_file():
            raise MasteringError("Masterizzazione non ha prodotto un file valido.")
        _, raw_tech = archive.inspect(raw, "master")
        guard.check()

        # Il mastering precede la normalizzazione, non la sostituisce: l'output
        # passa dallo stesso profilo loudness/true-peak di SIP-0024 prima di
        # diventare una versione consegnabile (SIP-0025).
        selected_profile = loudness.profile()
        output = directory / "mastered.wav"
        measured = loudness.apply_profile(
            raw,
            output,
            sample_rate=int(raw_tech["sample_rate"]),
            encoder=["-c:a", "pcm_s24le"],
            selected_profile=selected_profile,
        )
        guard.check()
        # Fuori dal lock: la misura del file intero richiede qualche secondo.
        metrics = master_metrics.measure_or_none(output)
        guard.check()

        output_media = None
        with factory() as session:
            try:
                g.vault_lock(session)
                from sqlalchemy import select

                job = session.scalar(
                    select(GenerationJob)
                    .where(GenerationJob.id == job_id)
                    .with_for_update()
                )
                assert job is not None
                source = session.get(TrackMedia, job.source_media_id)
                if (
                    job.token != token
                    or job.state != "running"
                    or source is None
                    or not archive.available(source)
                    or source.sha256 != job.payload["source_sha256"]
                ):
                    raise Interrupted()
                with output.open("rb") as stream:
                    output_media = archive.store(
                        session,
                        track_id,
                        user_id,
                        "master",
                        stream,
                        filename,
                        source_media_id=source.id,
                        select_for_delivery=False,
                    )
                session.add(
                    loudness.analysis_row(output_media, selected_profile, measured)
                )
                if metrics is not None:
                    session.add(master_metrics.analysis_row(output_media, metrics))
                job.output_media_id = output_media.id
                job.state, job.phase = "succeeded", "Master masterizzato pronto"
                session.add(
                    AuditEvent(
                        kind="master.mastered",
                        subject=f"media:{output_media.id}",
                        detail=f"job={job.id} source={source.id}",
                    )
                )
                g.touch(session, track_id)
                session.commit()
            except Exception:
                if output_media:
                    vault.destroy(output_media.storage_path)
                raise
    finally:
        # Il riferimento non deve sopravvivere al job, a prescindere dall'esito.
        vault.destroy(reference_path)
