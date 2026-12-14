"""Experimental stem transcription, private temporary results (SIP-0069)."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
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
from app.services import mp3_export, process, stems, vault
from app.services import track_archive as archive

ENGINE = "basic-pitch-0.4.0-onnx-notes-v1"
MODEL_SHA256 = "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec"
PROGRAMS = {"piano": 0, "guitar": 24, "bass": 32, "vocals": 53, "other": 0, "drums": 0}


class MidiError(ValueError):
    pass


def validate(media: TrackMedia | None) -> TrackMedia:
    settings = get_settings()
    if not settings.sp_midi_enabled:
        raise MidiError("MIDI non abilitato.")
    if media is None or media.role != "stem" or not archive.available(media):
        raise MidiError("Seleziona uno stem disponibile.")
    if media.stem_role not in PROGRAMS:
        raise MidiError("Tipo di stem non supportato.")
    duration = float(media.technical.get("duration") or 0)
    if (
        not math.isfinite(duration)
        or not 0 < duration <= settings.sp_midi_max_duration_sec
    ):
        raise MidiError(
            f"Durata non valida: massimo {settings.sp_midi_max_duration_sec} secondi."
        )
    return media


def result_payload(session: Session, job: GenerationJob) -> dict:
    preview = (
        session.get(Asset, job.payload.get("preview_asset_id"))
        if job.payload.get("preview_asset_id")
        else None
    )
    return {
        **g.job_payload(job),
        "preview_asset_id": preview.id if preview and g.available(preview) else None,
        "note_count": job.payload.get("note_count"),
    }


def enqueue(session: Session, media: TrackMedia, user_id: int) -> GenerationJob:
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    validate(media)
    engine = "drumscript-0.2.1-dsp-gm-v1" if media.stem_role == "drums" else ENGINE
    request_key = g.digest([engine, media.id, media.sha256])
    previous = session.scalar(
        select(GenerationJob)
        .where(
            GenerationJob.kind == "stem_midi",
            GenerationJob.payload["request_key"].as_string() == request_key,
        )
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if previous and (
        previous.state in g.ACTIVE
        or (
            previous.state == "succeeded"
            and g.available(session.get(Asset, previous.output_id))
            and result_payload(session, previous)["preview_asset_id"]
        )
    ):
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="stem_midi",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
            "engine": engine,
            "progress_percent": 0,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="stem.midi_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = validate(session.get(TrackMedia, job.source_media_id))
        source_path = archive.media_path(source)
        duration = float(source.technical["duration"])
        role = source.stem_role
        job.phase = "Caricamento modello MIDI locale"
        session.commit()
    progress_path = directory / "midi-progress.json"
    last_percent = -1

    def progress_tick(_elapsed: float) -> None:
        nonlocal last_percent
        if not progress_path.is_file():
            return
        data = json.loads(progress_path.read_text())
        percent = max(0, min(99, int(data["percent"])))
        if percent <= last_percent:
            return
        last_percent = percent
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            if job and job.token == token and job.state == "running":
                job.phase = (
                    "Sintesi anteprima MIDI"
                    if percent >= 92
                    else "Trascrizione note MIDI"
                )
                job.payload = {**job.payload, "progress_percent": percent}
                session.commit()

    result = process.run(
        [
            sys.executable,
            "-m",
            "app.services.midi_child",
            str(source_path),
            str(directory),
            str(role),
            str(duration),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=get_settings().sp_midi_timeout_sec,
        _on_tick=progress_tick,
    )
    guard.check()
    if result.returncode == 3:
        # Nessuna nota: esito esplicito, non un MIDI vuoto da scaricare.
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job is not None
            if job.token != token or job.state != "running":
                raise g.GenerationError("Lavorazione MIDI interrotta.")
            job.state, job.phase = "failed", "Nessuna nota rilevata"
            job.error = (
                "Nessuna nota melodica rilevata. "
                "Prova uno stem più pulito o un'altra separazione."
            )
            job.payload = {
                **job.payload,
                "progress_percent": 100,
                "elapsed_seconds": max(
                    0, int((g.now() - job.created_at).total_seconds())
                ),
            }
            session.add(AuditEvent(kind="stem.midi_empty", subject=f"job:{job.id}"))
            session.commit()
        return
    midi_path, preview_path = directory / "notes.mid", directory / "preview.wav"
    if result.returncode or not midi_path.is_file() or not preview_path.is_file():
        raise MidiError("Trascrizione MIDI locale fallita.")
    metadata = json.loads((directory / "midi-result.json").read_text())
    if metadata["note_count"] <= 0 or midi_path.read_bytes()[:4] != b"MThd":
        raise MidiError("MIDI senza note o non valido.")
    if abs(float(metadata["duration"]) - duration) > 0.1:
        raise MidiError("Durata anteprima MIDI non valida.")
    published: list[Path] = []
    try:
        with factory() as session:
            g.vault_lock(session)
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
            )
            assert job is not None
            source = session.get(TrackMedia, job.source_media_id)
            if (
                job.token != token
                or job.state != "running"
                or not archive.available(source)
                or source.sha256 != job.payload["source_sha256"]
            ):
                raise g.GenerationError("Stem cambiato durante la trascrizione.")
            track = session.get(Track, source.track_id)
            assert track is not None
            stem_name = stems.STEM_LABELS.get(role or "", "Stem").lower()
            base = Path(mp3_export.safe_filename("", track.title)).stem
            filename = f"{base}-stem-{stem_name}-v{source.version}"
            expires = g.now() + timedelta(hours=get_settings().sp_midi_ttl_hours)
            assets = []
            for path, suffix, mime in [
                (midi_path, ".mid", "audio/midi"),
                (preview_path, "-preview.wav", "audio/wav"),
            ]:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                target = vault.vault_root() / f"{job.key[:32]}{suffix}"
                path.replace(target)
                published.append(target)
                asset = Asset(
                    track_id=track.id,
                    original_filename=filename + suffix,
                    content_type=mime,
                    size_bytes=target.stat().st_size,
                    sha256=digest,
                    storage_path=str(target),
                    kind=AssetKind.DERIVED,
                    derived_from_media_id=source.id,
                    state=AssetState.UPLOADED,
                    expires_at=expires,
                )
                session.add(asset)
                session.flush()
                assets.append(asset)
            job.output_id = assets[0].id
            job.state, job.phase = "succeeded", "MIDI e anteprima pronti"
            job.payload = {
                **job.payload,
                "preview_asset_id": assets[1].id,
                "note_count": metadata["note_count"],
                "progress_percent": 100,
                "elapsed_seconds": max(
                    0, int((g.now() - job.created_at).total_seconds())
                ),
            }
            session.add(AuditEvent(kind="stem.midi_exported", subject=f"job:{job.id}"))
            g.touch(session, track.id)
            session.commit()
    except Exception:
        for path in published:
            vault.destroy(str(path))
        raise


def complete(session: Session, track: Track, sources: list[TrackMedia]) -> bytes:
    """Merge available outputs from one server-selected separation, in memory."""
    import io

    import pretty_midi

    if not get_settings().sp_midi_enabled:
        raise MidiError("MIDI non abilitato.")
    if not 0 < len(sources) <= len(PROGRAMS):
        raise MidiError("Separazione non valida.")
    merged = pretty_midi.PrettyMIDI(initial_tempo=120)
    root = vault.vault_root().resolve()
    for source in sources:
        if source.track_id != track.id:
            raise MidiError("Stem non appartenente al brano.")
        validate(source)
        job = session.scalar(
            select(GenerationJob)
            .join(Campaign)
            .where(
                Campaign.track_id == track.id,
                GenerationJob.kind == "stem_midi",
                GenerationJob.source_media_id == source.id,
            )
            .order_by(GenerationJob.id.desc())
            .limit(1)
        )
        if job is None or job.state != "succeeded":
            continue
        asset = session.get(Asset, job.output_id)
        if not g.available(asset):
            continue
        if (
            asset is None
            or asset.track_id != track.id
            or asset.derived_from_media_id != source.id
            or asset.content_type != "audio/midi"
            or asset.kind != AssetKind.DERIVED
            or not asset.storage_path
        ):
            raise MidiError("Risultato MIDI non valido.")
        path = Path(asset.storage_path).resolve()
        if not path.is_relative_to(root):
            raise MidiError("Risultato MIDI non disponibile.")
        try:
            with path.open("rb") as stream:
                data = stream.read(8 * 1024 * 1024 + 1)
            if (
                len(data) > 8 * 1024 * 1024
                or hashlib.sha256(data).hexdigest() != asset.sha256
            ):
                raise MidiError("Risultato MIDI non valido: rigenera lo stem.")
            detected = pretty_midi.PrettyMIDI(io.BytesIO(data))
        except (OSError, ValueError, EOFError, IndexError, KeyError) as exc:
            raise MidiError("MIDI non leggibile: rigenera lo stem.") from exc
        role = source.stem_role or "other"
        instrument = pretty_midi.Instrument(
            program=PROGRAMS[role],
            is_drum=role == "drums",
            name=stems.STEM_LABELS[role],
        )
        for item in detected.instruments:
            instrument.notes.extend(item.notes)
        if instrument.notes:
            merged.instruments.append(instrument)
    if not merged.instruments:
        raise MidiError(
            "Genera prima almeno un MIDI: nessun risultato pronto disponibile."
        )
    output = io.BytesIO()
    merged.write(output)
    return output.getvalue()
