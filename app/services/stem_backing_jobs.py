"""Temporary original-minus-stem copies using existing jobs and vault (SIP-0071)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Asset,
    AssetKind,
    AssetState,
    AuditEvent,
    Campaign,
    GenerationDelivery,
    GenerationJob,
    Track,
    TrackMedia,
)
from app.services import generation as g
from app.services import media_metadata, mp3_export, process, stems, vault
from app.services import track_archive as archive
from app.services.stem_backing import BackingError, subtract

CONTRACT = "source-scale-v1"


def resolve(session: Session, track_id: int, run_id: int, target: str):
    run = session.get(GenerationJob, run_id)
    campaign = session.get(Campaign, run.campaign_id) if run else None
    if (
        target not in stems.STEM_NAMES
        or run is None
        or campaign is None
        or campaign.track_id != track_id
        or run.kind != "stems"
        or run.state != "succeeded"
    ):
        raise BackingError("Separazione non disponibile per questo brano.")
    if run.payload.get("amplitude_contract") != CONTRACT:
        raise BackingError(
            "Questa separazione usa la scala precedente. "
            "Avvia una nuova separazione per generare la base."
        )
    source = session.get(TrackMedia, run.source_media_id)
    stem_id = (run.payload.get("output_media_ids") or {}).get(target)
    stem = session.get(TrackMedia, stem_id) if stem_id else None
    if (
        source is None
        or stem is None
        or source.track_id != track_id
        or stem.track_id != track_id
        or source.role != "master"
        or stem.role != "stem"
        or stem.technical.get("codec") != "pcm_f32le"
        or stem.technical.get("sample_rate") != 44100
        or stem.technical.get("channels") != 2
        or stem.stem_role != target
        or stem.source_media_id != source.id
        or source.sha256 != run.payload.get("source_sha256")
        or not archive.available(source)
        or not archive.available(stem)
    ):
        raise BackingError(
            "Sorgente o strumento non più disponibili per questa separazione."
        )
    return source, stem


def enqueue(
    session: Session,
    track_id: int,
    run_id: int,
    target: str,
    user_id: int,
    bits: int = 24,
    speed_percent: int = 100,
) -> GenerationJob:
    if bits not in (16, 24):
        raise BackingError("Formato WAV non valido.")
    if speed_percent not in (75, 100):
        raise BackingError("Velocità della base non valida.")
    g.vault_lock(session)
    source, stem = resolve(session, track_id, run_id, target)
    request_key = g.digest(
        [
            "stem_backing",
            CONTRACT,
            run_id,
            source.id,
            source.sha256,
            stem.id,
            stem.sha256,
            bits,
            speed_percent,
        ]
    )
    previous = session.scalar(
        select(GenerationJob)
        .where(GenerationJob.payload["request_key"].as_string() == request_key)
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if previous and (
        previous.state in g.ACTIVE
        or (
            previous.state == "succeeded"
            and previous.output_id is not None
            and g.available(session.get(Asset, previous.output_id))
        )
    ):
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, track_id).id,
        source_media_id=source.id,
        kind="stem_backing",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "run_id": run_id,
            "target": target,
            "bits": bits,
            "speed_percent": speed_percent,
            "stem_id": stem.id,
            "source_sha256": source.sha256,
            "stem_sha256": stem.sha256,
            "request_key": request_key,
            "uploader_id": user_id,
            "progress_percent": 0,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="stems.backing_queued", subject=f"job:{job.id}"))
    g.touch(session, track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        campaign = session.get(Campaign, job.campaign_id)
        assert campaign is not None and campaign.track_id is not None
        track_id = campaign.track_id
        payload = dict(job.payload)
        bits = payload.get("bits", 24)
        speed_percent = payload.get("speed_percent", 100)
        if speed_percent not in (75, 100):
            raise BackingError("Velocità della base non valida.")
        if bits not in (16, 24):
            raise BackingError("Formato WAV non valido.")
        source, stem = resolve(session, track_id, payload["run_id"], payload["target"])
        if (
            source.sha256 != payload["source_sha256"]
            or stem.sha256 != payload["stem_sha256"]
            or stem.id != payload["stem_id"]
        ):
            raise BackingError("Materiali cambiati durante la lavorazione.")
        source_path, stem_path = archive.media_path(source), archive.media_path(stem)
        track = session.get(Track, track_id)
        assert track is not None
        filename = (
            Path(mp3_export.safe_filename("", track.title)).stem
            + "-senza-"
            + stems.STEM_LABELS[payload["target"]].lower()
            + ("-studio-75pct" if speed_percent == 75 else "")
            + f"-{bits}bit.wav"
        )

    last = -1

    def progress(percent: int) -> None:
        nonlocal last
        guard.check()
        if percent <= last:
            return
        with factory() as session:
            current = session.get(GenerationJob, job_id)
            if current is None or current.token != token or current.state != "running":
                raise Interrupted()
            current.phase = (
                "Preparazione sorgente" if percent < 20 else "Sottrazione strumento"
            )
            current.payload = {**current.payload, "progress_percent": percent}
            session.commit()
        last = percent

    progress(5)
    decoded = directory / "backing-source.wav"
    # Same 44.1 kHz stereo decoder contract as the baseline Demucs CLI.
    result = process.run(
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
            str(decoded),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise BackingError("Decodifica audio fallita.")
    output = directory / "backing.wav"
    measured = subtract(
        decoded, stem_path, output, lambda value: progress(20 + int(value * 0.7))
    )
    guard.check()
    if bits == 16 or speed_percent == 75:
        expected_duration = measured["duration_seconds"] * 100 / speed_percent
        if expected_duration * 44100 * 2 * (bits // 8) + 128 >= 2**32:
            raise BackingError("Brano troppo lungo per WAV RIFF standard.")
        converted = directory / "backing-export.wav"
        filters = (["atempo=0.75"] if speed_percent == 75 else []) + [
            "aresample=44100:dither_method=triangular"
        ]
        result = process.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(output),
                "-map",
                "0:a:0",
                "-vn",
                *media_metadata.STRIP_OPTIONS,
                "-af",
                ",".join(filters),
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                f"pcm_s{bits}le",
                "-rf64",
                "never",
                str(converted),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise BackingError("Conversione della base WAV fallita.")
        probed = mp3_export._probe(converted)
        streams = probed.get("streams", [])
        with converted.open("rb") as handle:
            header = handle.read(36)
        if (
            len(streams) != 1
            or streams[0].get("codec_name") != f"pcm_s{bits}le"
            or int(streams[0].get("sample_rate") or 0) != 44100
            or streams[0].get("channels") != 2
            or streams[0].get("bits_per_sample") != bits
            or abs(
                float(probed.get("format", {}).get("duration") or 0) - expected_duration
            )
            > 0.1
            or header[:4] != b"RIFF"
            or header[8:16] != b"WAVEfmt "
            or (bits == 16 and header[20:22] != b"\x01\x00")
        ):
            raise BackingError("La base WAV non supera la verifica.")
        output = converted
        progress(95)
    from app.services import wav_container

    wav_container.ensure_plain(output)
    guard.check()
    measured["bits"] = bits
    measured["speed_percent"] = speed_percent
    digest = hashlib.sha256()
    with output.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    target_path = None
    try:
        with factory() as session:
            g.vault_lock(session)
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
            )
            if job is None or job.token != token or job.state != "running":
                raise Interrupted()
            source, stem = resolve(
                session, track_id, payload["run_id"], payload["target"]
            )
            if (
                source.sha256 != payload["source_sha256"]
                or stem.sha256 != payload["stem_sha256"]
                or stem.id != payload["stem_id"]
            ):
                raise Interrupted()
            target_path = vault.vault_root() / f"{job.key[:32]}.wav"
            output.replace(target_path)
            asset = Asset(
                track_id=track_id,
                original_filename=filename,
                content_type="audio/wav",
                size_bytes=target_path.stat().st_size,
                sha256=digest.hexdigest(),
                storage_path=str(target_path),
                kind=AssetKind.DERIVED,
                derived_from_media_id=source.id,
                state=AssetState.UPLOADED,
                expires_at=g.now() + timedelta(hours=24),
            )
            session.add(asset)
            session.flush()
            job.output_id = asset.id
            job.state, job.phase = "succeeded", "Base senza strumento pronta"
            job.payload = {
                **job.payload,
                "progress_percent": 100,
                "backing_report": measured,
            }
            session.add(
                AuditEvent(kind="stems.backing_ready", subject=f"asset:{asset.id}")
            )
            g.touch(session, track_id)
            session.commit()
    except Exception:
        if target_path:
            vault.destroy(target_path)
        raise
