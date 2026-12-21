"""Local stem separation on CPU via Demucs (SIP-0028).

Distinct from mastering (SIP-0025): produces four derived audio tracks
(vocals/drums/bass/other) for promotional reuse — social extracts, remixes,
backing tracks — never a delivery/master substitute. The master itself is
never modified. Runs the Demucs CLI as a real subprocess (`process.run`) so
a job stays cancellable mid-run and a stuck separation cannot block the
worker forever, unlike an in-process library call.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent, GenerationDelivery, GenerationJob, TrackMedia
from app.services import generation as g
from app.services import process
from app.services import track_archive as archive

# Variante a sei sorgenti (SIP-0040): separa anche chitarra e pianoforte, che
# nel repertorio dell'autore finivano mescolati dentro "altro". Sostituisce la
# variante a quattro invece di affiancarla: e' un sovrainsieme, e due modelli
# selezionabili raddoppierebbero i pesi da scaricare e verificare.
MODEL = "htdemucs_6s"
MODEL_SIGNATURE = "5c90dfd2"
STEM_NAMES = ("vocals", "drums", "bass", "guitar", "piano", "other")
STEM_LABELS = {
    "vocals": "Voce",
    "drums": "Batteria",
    "bass": "Basso",
    "guitar": "Chitarra",
    "piano": "Pianoforte",
    "other": "Altro",
}
MODEL_FILENAME = "5c90dfd2-34c22ccb.th"
MODEL_URL = "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/" + MODEL_FILENAME
# Rilevata al primo download e confrontata con il prefisso pubblicato nel nome
# del file (34c22ccb), il 2026-09-19. Il prefisso da solo non basta: qui sta
# l'impronta intera, che e' cio' che la verifica confronta.
MODEL_SHA256 = "34c22ccb381c6f9fdbf324f04e1e2fe21aaaf293f5ded163a162697ff9a02ddd"
MODEL_SIZE = 54_996_327

# Sorgenti della variante precedente: una separazione gia' archiviata resta
# valida e va letta con le sue quattro righe, senza rifarla da sola.
LEGACY_STEM_NAMES = ("vocals", "drums", "bass", "other")


class StemsError(ValueError):
    pass


def enabled() -> bool:
    return get_settings().sp_stems_enabled


def model_directory() -> Path:
    return Path(get_settings().sp_stems_model_path)


def verify_model() -> Path:
    path = model_directory() / MODEL_FILENAME
    if not path.is_file() or path.stat().st_size != MODEL_SIZE:
        raise StemsError("Pesi Demucs mancanti o dimensione non valida.")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != MODEL_SHA256:
        raise StemsError("Hash SHA-256 dei pesi Demucs non valido.")
    return path


def _write_bag(directory: Path) -> None:
    """Il file che dice a Demucs quale peso comporre il modello."""
    (directory / f"{MODEL}.yaml").write_text(f"models: ['{MODEL_SIGNATURE}']\n")


def prepare_model() -> Path:
    directory = model_directory()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / MODEL_FILENAME
    if path.exists():
        verified = verify_model()
        _write_bag(directory)
        return verified
    temporary = directory / f".{MODEL_FILENAME}.download-{os.getpid()}"
    try:
        with urlopen(MODEL_URL, timeout=120) as response, temporary.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        os.chmod(temporary, 0o600)
        if temporary.stat().st_size != MODEL_SIZE:
            raise StemsError("Download pesi Demucs incompleto.")
        os.replace(temporary, path)
        verify_model()
        _write_bag(directory)
        return path
    finally:
        temporary.unlink(missing_ok=True)


PROFILES = {"standard": (1, 0.25), "accurate": (4, 0.5)}


def enqueue(
    session: Session,
    media: TrackMedia,
    user_id: int,
    quality: str = "standard",
    regenerate_after: int | None = None,
) -> GenerationJob:
    if quality not in PROFILES:
        raise StemsError("Profilo di separazione non valido.")
    if not enabled():
        raise StemsError("Separazione stem non abilitata.")
    if media.role != "master" or not archive.available(media):
        raise StemsError("Selezionare una versione master disponibile.")

    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "master" or not archive.available(media):
        raise StemsError("Selezionare una versione master disponibile.")

    active = session.scalar(
        select(GenerationJob)
        .where(
            GenerationJob.kind == "stems",
            GenerationJob.source_media_id == media.id,
            GenerationJob.state.in_(g.ACTIVE),
        )
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if active:
        return active
    # Version the amplitude contract so old rescaled outputs are never reused.
    key_parts = ["stems", MODEL, media.id, media.sha256]
    if quality != "standard":
        key_parts.append(quality)
    key_parts.append("source-scale-v1")
    request_key = g.digest(key_parts)
    previous = session.scalar(
        select(GenerationJob)
        .where(GenerationJob.payload["request_key"].as_string() == request_key)
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if previous:
        if previous.state in g.ACTIVE:
            return previous
        if previous.state == "succeeded" and regenerate_after != previous.id:
            ids = previous.payload.get("output_media_ids") or {}
            if ids and all(
                archive.available(session.get(TrackMedia, mid)) for mid in ids.values()
            ):
                return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="stems",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "model": MODEL,
            "amplitude_contract": "source-scale-v1",
            "quality": quality,
            "shifts": PROFILES[quality][0],
            "overlap": PROFILES[quality][1],
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
            "progress_percent": 0,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="stems.queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if source is None or not archive.available(source):
            raise StemsError("Master di partenza non più disponibile.")
        source_path = archive.media_path(source)
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        stem_name = Path(source.original_filename).stem or "master"

    duration = max(float(source.technical.get("duration") or 0), 1.0)
    quality = job.payload.get("quality", "standard")
    if quality not in PROFILES:
        raise StemsError("Profilo di separazione non valido.")
    shifts, overlap = PROFILES[quality]
    cost_factor = 6 if quality == "accurate" else 1
    expected_seconds = max(duration * 4.0 * cost_factor, 30.0)
    last_progress = 4

    def report_progress(elapsed: float) -> None:
        nonlocal last_progress
        progress = min(90, max(5, int(5 + elapsed / expected_seconds * 85)))
        if progress <= last_progress:
            return
        with factory() as session:
            current = session.get(GenerationJob, job_id)
            if current and current.token == token and current.state == "running":
                current.payload = {**current.payload, "progress_percent": progress}
                current.phase = f"Separazione stem · {progress}% (stima)"
                session.commit()
                last_progress = progress

    verify_model()
    separation_source = directory / "stem-source.wav"
    decoded = process.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-vn",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_f32le",
            str(separation_source),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if decoded.returncode:
        raise StemsError("Decodifica sorgente stem fallita.")
    guard.check()
    out_dir = directory / "separated"
    result = process.run(
        [
            "demucs",
            "-n",
            MODEL,
            "--repo",
            str(model_directory()),
            "--float32",
            "--clip-mode",
            "none",
            "--device",
            "cpu",
            "--shifts",
            str(shifts),
            "--overlap",
            str(overlap),
            "-o",
            str(out_dir),
            str(separation_source),
        ],
        timeout=get_settings().sp_stems_timeout_sec * cost_factor,
        _on_tick=report_progress,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise StemsError("Separazione stem fallita.")
    produced = out_dir / MODEL / separation_source.stem
    outputs = {name: produced / f"{name}.wav" for name in STEM_NAMES}
    missing = [name for name, path in outputs.items() if not path.is_file()]
    if missing:
        raise StemsError("Demucs non ha prodotto tutti gli stem attesi.")
    guard.check()

    settings = get_settings()
    profile = None
    if settings.sp_music_analysis_enabled and settings.sp_music_analysis_deep_enabled:
        from app.services import music_analysis

        profile = music_analysis.stem_profile(outputs, duration)
        guard.check()

    output_media_objs: list[TrackMedia] = []
    output_media_ids: dict[str, int] = {}
    with factory() as session:
        try:
            g.vault_lock(session)
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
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
            for name, path in outputs.items():
                with path.open("rb") as stream:
                    stem_media = archive.store(
                        session,
                        track_id,
                        user_id,
                        "stem",
                        stream,
                        f"{stem_name}-{name}.wav",
                        source_media_id=source.id,
                    )
                stem_media.stem_role = name
                output_media_objs.append(stem_media)
                output_media_ids[name] = stem_media.id
            job.payload = {
                **job.payload,
                "output_media_ids": output_media_ids,
                "instrumentation": profile,
                "progress_percent": 100,
            }
            job.state, job.phase = "succeeded", "Stem pronti"
            session.add(
                AuditEvent(
                    kind="stems.separated",
                    subject=f"job:{job.id}",
                    detail=f"source={source.id} media={list(output_media_ids.values())}",
                )
            )
            g.touch(session, track_id)
            session.commit()
        except Exception:
            from app.services import vault

            for media in output_media_objs:
                vault.destroy(media.storage_path)
            raise
