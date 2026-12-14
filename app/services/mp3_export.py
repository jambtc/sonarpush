"""Copie temporanee del master: MP3 taggato e WAV tastiere (SIP-0034/0068).

E' un derivato per ascolto e condivisione, non un file di consegna: vive nel
vault con scadenza, non entra nell'archivio delle versioni e non compare in
nessun pacchetto per il distributore.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Asset,
    AssetKind,
    AssetState,
    AuditEvent,
    GenerationDelivery,
    GenerationJob,
    Release,
    ReleaseTrack,
    Track,
    TrackCollection,
    TrackCollectionItem,
    TrackMedia,
)
from app.services import distribution as d
from app.services import generation as g
from app.services import media_metadata, process, vault
from app.services import track_archive as archive

PHASES = ("Preparazione", "Conversione", "Inserimento tag", "Verifica")


class Mp3ExportError(ValueError):
    pass


def _clean(value: object) -> str:
    """Testo di un tag: mai un percorso, mai un'opzione, mai un a capo."""
    text = str(value or "").strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:250]


def safe_filename(artist: str, title: str) -> str:
    """Nome ricostruito dal server, mai derivato da un nome fornito dall'utente."""
    raw = " - ".join(part for part in (_clean(artist), _clean(title)) if part)
    folded = unicodedata.normalize("NFKD", raw or "brano")
    ascii_only = folded.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9 ._-]+", " ", ascii_only)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-") or "brano"
    return f"{cleaned[:80]}.mp3"


def releases_for(session: Session, track_id: int) -> list[Release]:
    return list(
        session.scalars(
            select(Release)
            .join(ReleaseTrack)
            .where(ReleaseTrack.track_id == track_id)
            .order_by(Release.id)
        )
    )


def tags_for(
    session: Session,
    track: Track,
    release: Release | None,
    collection: TrackCollection | None = None,
    track_number: int | None = None,
    year_override: int | None = None,
) -> dict[str, object]:
    """I valori che finiranno nel file, ricavati dalla scheda e dalla release.

    Nessun campo viene inventato: cio' che la scheda non ha resta vuoto e viene
    semplicemente omesso dal file.
    """
    catalog = d.Catalog(**track.catalog)
    data = d.ReleaseData(**release.data) if release else None
    link = (
        session.scalar(
            select(ReleaseTrack).where(
                ReleaseTrack.release_id == release.id,
                ReleaseTrack.track_id == track.id,
            )
        )
        if release
        else None
    )
    total = (
        session.scalar(
            select(ReleaseTrack)
            .where(ReleaseTrack.release_id == release.id)
            .order_by(ReleaseTrack.position.desc())
        )
        if release
        else None
    )
    collection_item = None
    collection_total = None
    if collection is not None:
        collection_item = session.scalar(
            select(TrackCollectionItem).where(
                TrackCollectionItem.collection_id == collection.id,
                TrackCollectionItem.track_id == track.id,
            )
        )
        if collection_item is None:
            raise Mp3ExportError("La playlist scelta non contiene questo brano.")
        collection_total = session.scalar(
            select(func.count(TrackCollectionItem.id)).where(
                TrackCollectionItem.collection_id == collection.id
            )
        )
    # L'anno che conta e' quello dell'uscita davvero avvenuta; se la release
    # non e' ancora uscita vale la data pianificata, e solo in ultimo la data
    # di una pubblicazione precedente dichiarata nella scheda.
    year = ""
    for candidate in (
        getattr(data, "actual_date", None),
        getattr(data, "planned_date", None),
        catalog.original_release_date,
    ):
        if candidate:
            year = str(candidate.year)
            break
    selected_position = track_number or (
        collection_item.position
        if collection_item is not None
        else (link.position if link is not None else None)
    )
    selected_total = (
        collection_total
        if collection is not None
        else (total.position if total is not None else None)
    )
    return {
        "title": _clean(track.title),
        "artist": _clean(catalog.artist),
        "album": _clean(
            collection.title
            if collection is not None
            else (release.title if release else "")
        ),
        "album_artist": _clean(
            (getattr(data, "artist", "") if data else "") or catalog.artist
        ),
        "track": (
            f"{selected_position}/{selected_total}"
            if selected_position and selected_total
            else str(selected_position or "")
        ),
        "disc": (
            str(link.disc) if link and collection is None else ("1" if collection else "")
        ),
        "year": str(year_override) if year_override else year,
        "release_id": release.id if release else None,
        "collection_id": collection.id if collection else None,
    }


def review(
    session: Session,
    media: TrackMedia,
    release: Release | None,
    collection: TrackCollection | None = None,
    track_number: int | None = None,
    year_override: int | None = None,
) -> dict:
    """Cosa finira' nel file, in sola lettura, prima di generare.

    Valida come l'accodamento: una copertina o una versione non selezionata non
    hanno una revisione da mostrare, e chiederla e' un errore, non una risposta
    vuota.
    """
    _validate(media)
    track = session.get(Track, media.track_id)
    assert track is not None
    if media.id != track.selected_master_media_id:
        raise Mp3ExportError("La copia si genera dal master selezionato.")
    tags = tags_for(session, track, release, collection, track_number, year_override)
    cover = _cover_for(session, track)
    settings = get_settings()
    return {
        "media_id": media.id,
        "version": media.version,
        "tags": tags,
        "missing": [
            key
            for key, value in tags.items()
            if key not in ("release_id", "collection_id") and not value
        ],
        "cover_media_id": cover.id if cover else None,
        "bitrate_kbps": settings.sp_mp3_export_bitrate_kbps,
        "cover_max_px": settings.sp_mp3_export_cover_max_px,
        "id3_version": settings.sp_mp3_export_id3_version,
        "ttl_hours": settings.sp_mp3_export_ttl_hours,
    }


def _cover_for(session: Session, track: Track) -> TrackMedia | None:
    if track.selected_cover_media_id:
        selected = session.get(TrackMedia, track.selected_cover_media_id)
        if selected and archive.available(selected):
            return selected
    for cover in session.scalars(
        select(TrackMedia)
        .where(TrackMedia.track_id == track.id, TrackMedia.role == "cover")
        .order_by(TrackMedia.version.desc())
    ):
        if archive.available(cover):
            return cover
    return None


def _validate(media: TrackMedia | None) -> TrackMedia:
    if media is None or media.role != "master" or not archive.available(media):
        raise Mp3ExportError("Selezionare una versione master disponibile.")
    track = media.track_id
    assert track is not None
    return media


def enqueue(
    session: Session,
    media: TrackMedia,
    user_id: int,
    release_id: int | None,
    collection_id: int | None = None,
    track_number: int | None = None,
    year_override: int | None = None,
    *,
    export_format: str = "mp3",
) -> GenerationJob:
    if export_format not in ("mp3", "keyboard_wav"):
        raise Mp3ExportError("Formato di esportazione non valido.")
    keyboard = export_format == "keyboard_wav"
    kind = "keyboard_export" if keyboard else "mp3_export"
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    _validate(media)
    track = session.get(Track, media.track_id)
    assert track is not None
    if media.id != track.selected_master_media_id:
        raise Mp3ExportError("La copia si genera dal master selezionato.")

    release = None
    if release_id is not None:
        release = session.get(Release, release_id)
        if release is None or release.id not in {
            r.id for r in releases_for(session, track.id)
        }:
            raise Mp3ExportError("La release scelta non contiene questo brano.")

    collection = None
    if collection_id is not None:
        if release is not None:
            raise Mp3ExportError("Scegli una release oppure una playlist, non entrambe.")
        collection = session.get(TrackCollection, collection_id)
        if collection is None:
            raise Mp3ExportError("Playlist inesistente.")

    settings = get_settings()
    cover = None if keyboard else _cover_for(session, track)
    tags = tags_for(session, track, release, collection, track_number, year_override)
    payload = {
        "tags": tags,
        "cover_media_id": cover.id if cover else None,
        "cover_sha256": cover.sha256 if cover else None,
        "bitrate_kbps": settings.sp_mp3_export_bitrate_kbps,
        "cover_max_px": settings.sp_mp3_export_cover_max_px,
        "id3_version": settings.sp_mp3_export_id3_version,
    }
    if keyboard:
        payload = {
            "tags": {"artist": d.Catalog(**track.catalog).artist, "title": track.title},
            "sample_rate": 44100,
            "bits": 16,
            "channels": 2,
        }
    request_key = g.digest([kind, media.id, media.sha256, payload])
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
            and g.available(session.get(Asset, previous.output_id))
        )
    ):
        return previous

    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, track.id).id,
        source_media_id=media.id,
        kind=kind,
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            **payload,
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
            "progress_percent": 0,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(
        AuditEvent(
            kind="master.keyboard_queued" if keyboard else "master.mp3_queued",
            subject=f"job:{job.id}",
        )
    )
    g.touch(session, track.id)
    return job


def enqueue_keyboard(session: Session, media: TrackMedia, user_id: int) -> GenerationJob:
    return enqueue(session, media, user_id, None, export_format="keyboard_wav")


def _progress(factory, job_id: int, phase: str, percent: int) -> None:
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        if job is None or job.state != "running":
            return
        job.phase = phase
        job.payload = {**job.payload, "progress_percent": percent}
        session.commit()


def _probe(path: Path) -> dict:
    result = process.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,bit_rate,format_name:stream=codec_type,codec_name,sample_rate,channels,bits_per_sample",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Mp3ExportError("Copia audio non rileggibile.")
    return json.loads(result.stdout)


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    settings = get_settings()
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if source is None or not archive.available(source):
            raise Mp3ExportError("Master non piu' disponibile.")
        source_path = archive.media_path(source)
        source_duration = float(source.technical.get("duration") or 0)
        track_id = source.track_id
        payload = dict(job.payload)
        cover_id = payload.get("cover_media_id")
        cover_path = None
        if cover_id:
            cover = session.get(TrackMedia, cover_id)
            if cover is not None and archive.available(cover):
                cover_path = archive.media_path(cover)
        job.phase, job.payload = PHASES[0], {**job.payload, "progress_percent": 10}
        session.commit()

    keyboard = job.kind == "keyboard_export"
    extension = ".wav" if keyboard else ".mp3"
    mime = "audio/wav" if keyboard else "audio/mpeg"
    label = "WAV per tastiere" if keyboard else "MP3"
    tags = payload["tags"]
    output = directory / f"export{extension}"
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-v",
        "error",
        "-y",
        "-i",
        str(source_path),
    ]
    if keyboard:
        if source_duration * 176400 + 44 >= 2**32:
            raise Mp3ExportError("Brano troppo lungo per WAV RIFF standard.")
        command += [
            "-map",
            "0:a:0",
            "-vn",
            *media_metadata.STRIP_OPTIONS,
            "-af",
            "aresample=44100:dither_method=triangular",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            "-rf64",
            "never",
        ]
    else:
        if cover_path is not None:
            side = payload["cover_max_px"]
            command += [
                "-i",
                str(cover_path),
                "-map",
                "0:a",
                "-map",
                "1:v",
                "-c:v",
                "mjpeg",
                "-filter:v",
                f"scale={side}:{side}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={side}:{side}",
                "-metadata:s:v",
                "title=Album cover",
                "-metadata:s:v",
                "comment=Cover (front)",
                "-disposition:v",
                "attached_pic",
            ]
        else:
            command += ["-map", "0:a"]
        command += [
            *media_metadata.STRIP_OPTIONS,
            "-c:a",
            "libmp3lame",
            "-b:a",
            f"{payload['bitrate_kbps']}k",
            "-id3v2_version",
            str(payload["id3_version"]),
            "-write_id3v1",
            "0",
            "-write_xing",
            "1",
        ]
        for key, meta in (
            ("title", "title"),
            ("artist", "artist"),
            ("album", "album"),
            ("album_artist", "album_artist"),
            ("track", "track"),
            ("disc", "disc"),
            ("year", "date"),
        ):
            value = tags.get(key)
            if value:
                # Valore di metadato, non stringa di shell: FFmpeg riceve argomenti
                # separati e non interpreta il contenuto.
                command += ["-metadata", f"{meta}={value}"]
    command.append(str(output))

    _progress(factory, job_id, PHASES[1], 35)
    result = process.run(command, capture_output=True, text=True, check=False)
    if result.returncode or not output.is_file():
        raise Mp3ExportError(f"Conversione {label} fallita.")
    guard.check()

    _progress(factory, job_id, PHASES[3], 80)
    probed = _probe(output)
    duration = float(probed.get("format", {}).get("duration") or 0)
    bitrate = int(probed.get("format", {}).get("bit_rate") or 0)
    streams = probed.get("streams", [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    has_picture = any(s.get("codec_type") == "video" for s in streams)
    if keyboard:
        audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
        if (
            len(streams) != 1
            or len(audio) != 1
            or audio[0].get("codec_name") != "pcm_s16le"
            or int(audio[0].get("sample_rate") or 0) != 44100
            or audio[0].get("channels") != 2
            or audio[0].get("bits_per_sample") != 16
            or (source_duration and abs(duration - source_duration) > 0.1)
        ):
            raise Mp3ExportError("Il WAV per tastiere non supera la verifica.")
        with output.open("rb") as handle:
            header = handle.read(36)
        if (
            header[:4] != b"RIFF"
            or header[8:16] != b"WAVEfmt "
            or header[20:22] != b"\x01\x00"
        ):
            raise Mp3ExportError("Intestazione WAV non compatibile.")
    else:
        expected = payload["bitrate_kbps"] * 1000
        if (
            not has_audio
            or (source_duration and abs(duration - source_duration) > 1.0)
            or abs(bitrate - expected) > expected * 0.1
            or (cover_path is not None and not has_picture)
        ):
            raise Mp3ExportError("La copia MP3 non supera la verifica.")

        head = output.open("rb").read(4)
        if head[:3] != b"ID3":
            raise Mp3ExportError("Tag ID3 assenti nella copia MP3.")

    guard.check()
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
            or source is None
            or not archive.available(source)
            or source.sha256 != job.payload["source_sha256"]
        ):
            raise g.GenerationError("Materiali cambiati durante la conversione.")

        digest = hashlib.sha256()
        with output.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        target = vault.vault_root() / f"{job.key[:32]}{extension}"
        output.replace(target)
        asset = Asset(
            track_id=track_id,
            original_filename=(
                Path(safe_filename(tags.get("artist", ""), tags.get("title", ""))).stem
                + "-tastiere.wav"
                if keyboard
                else safe_filename(tags.get("artist", ""), tags.get("title", ""))
            ),
            content_type=mime,
            size_bytes=target.stat().st_size,
            sha256=digest.hexdigest(),
            storage_path=str(target),
            kind=AssetKind.DERIVED,
            derived_from_media_id=source.id,
            state=AssetState.UPLOADED,
            expires_at=g.now() + timedelta(hours=settings.sp_mp3_export_ttl_hours),
        )
        session.add(asset)
        session.flush()
        job.output_id = asset.id
        job.state, job.phase = "succeeded", f"Copia {label} pronta"
        job.payload = {**job.payload, "progress_percent": 100}
        session.add(
            AuditEvent(
                kind="master.keyboard_exported" if keyboard else "master.mp3_exported",
                subject=f"asset:{asset.id}",
                detail=f"job={job.id} media={source.id}",
            )
        )
        g.touch(session, track_id)
        session.commit()
