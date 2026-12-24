"""EBU R128 analysis and optional versioned master normalization (SIP-0024)."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.models import (
    AuditEvent,
    GenerationDelivery,
    GenerationJob,
    MasterLoudnessAnalysis,
    TrackMedia,
)
from app.services import generation as g
from app.services import master_metrics, process, wav_container
from app.services import track_archive as archive

PROFILE_ID = "spotify-loudness-2026-09-09-v1"
PROFILE_SOURCE = "https://support.spotify.com/us/artists/article/loudness-normalization/"
TARGET_LRA = 11.0
MATERIAL_KINDS = ("loudness", "normalize", "remaster_24bit")

# Soglia di eleggibilita' lossless dichiarata da Spotify (SIP-0026), verificata
# il 2026-09-09: sotto questi valori il file viene upconvertito ma non e'
# eleggibile per la riproduzione lossless. Nessun rilevamento di sorgenti gia'
# compresse con perdita: l'indicazione riflette solo il contenitore dichiarato.
LOSSLESS_MIN_BIT_DEPTH = 16
LOSSLESS_MIN_SAMPLE_RATE = 44100
LOSSLESS_SOURCE = "https://support.spotify.com/us/artists/article/audio-file-formats/"

# Solo i contenitori PCM non compressi hanno un bit depth reale da poter
# alzare senza inventare risoluzione: niente remaster-contenitore per mp3/aac/
# wma, dove non ci sarebbe nulla di vero da preservare a una profondita' piu'
# alta.
CONTAINER_24BIT_ENCODING = {
    "audio/wav": (".wav", "pcm_s24le"),
    "audio/aiff": (".aiff", "pcm_s24be"),
}


def lossless_eligibility(media: TrackMedia) -> dict:
    tech = media.technical
    bit_depth = tech.get("bit_depth")
    sample_rate = tech.get("sample_rate")
    if not sample_rate or bit_depth is None:
        status = "da_verificare"
    elif bit_depth >= LOSSLESS_MIN_BIT_DEPTH and sample_rate >= LOSSLESS_MIN_SAMPLE_RATE:
        status = "eleggibile"
    else:
        status = "non_eleggibile"
    return {
        "status": status,
        "bit_depth": bit_depth,
        "sample_rate": sample_rate,
        "source": LOSSLESS_SOURCE,
    }


def container_remaster_eligible(media: TrackMedia) -> bool:
    """Solo per un vero difetto di bit depth: il campionamento basso non si

    corregge alzando il contenitore, e Spotify lo ricampiona comunque server
    side secondo la stessa fonte.
    """
    eligibility = lossless_eligibility(media)
    bit_depth = eligibility["bit_depth"]
    return (
        media.content_type in CONTAINER_24BIT_ENCODING
        and bit_depth is not None
        and bit_depth < LOSSLESS_MIN_BIT_DEPTH
    )


def profile() -> dict:
    settings = get_settings()
    return {
        "id": PROFILE_ID,
        "verified_at": "2026-09-09",
        "source": PROFILE_SOURCE,
        "target_lufs": settings.sp_master_loudness_target_lufs,
        "true_peak_ceiling_dbtp": settings.sp_master_true_peak_ceiling_db,
        "tolerance_lufs": settings.sp_master_loudness_tolerance_lufs,
        "target_lra_lu": TARGET_LRA,
    }


def analysis_key(media: TrackMedia, selected_profile: dict | None = None) -> str:
    return g.digest(
        ["ebu-r128-v1", media.id, media.sha256, selected_profile or profile()]
    )


def analysis_for(
    session, media: TrackMedia, selected_profile: dict | None = None
) -> MasterLoudnessAnalysis | None:
    return session.get(MasterLoudnessAnalysis, analysis_key(media, selected_profile))


def complete(session, media: TrackMedia, selected_profile: dict) -> bool:
    """Loudness e misure tecniche (SIP-0104) gia' salvate per questa versione."""
    return (
        analysis_for(session, media, selected_profile) is not None
        and master_metrics.analysis_for(session, media) is not None
    )


def _validate_master(media: TrackMedia | None) -> TrackMedia:
    if media is None or media.role != "master" or not archive.available(media):
        raise archive.ArchiveError("Selezionare una versione master disponibile.")
    return media


def _enqueue(session, media: TrackMedia, user_id: int, kind: str, payload: dict):
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    _validate_master(media)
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
            and (
                # Una misura riuscita si riusa solo se ha salvato tutto: le
                # versioni misurate prima di SIP-0104 non hanno le misure
                # tecniche, e una misura tecnica fallita si puo' ritentare.
                complete(session, media, payload["profile"])
                if kind == "loudness"
                else archive.available(session.get(TrackMedia, previous.output_media_id))
            )
        )
    ):
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind=kind,
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            **payload,
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind=f"master.{kind}_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def enqueue_analysis(session, media: TrackMedia, user_id: int) -> GenerationJob:
    selected_profile = profile()
    payload = {"profile": selected_profile, "metrics": master_metrics.VERSION}
    if not complete(session, media, selected_profile):
        return _enqueue(session, media, user_id, "loudness", payload)

    # Non creare una consegna outbox quando il risultato immutabile esiste gia'.
    # Conserviamo comunque una storia job idempotente per la risposta API/UI.
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    _validate_master(media)
    request_key = g.digest(["loudness", media.id, media.sha256, payload])
    previous = session.scalar(
        select(GenerationJob)
        .where(GenerationJob.payload["request_key"].as_string() == request_key)
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if previous:
        if previous.state == "succeeded":
            return previous
        if previous.state in g.ACTIVE:
            previous.state, previous.phase = "succeeded", "Analisi loudness pronta"
            delivery = session.scalar(
                select(GenerationDelivery).where(
                    GenerationDelivery.job_id == previous.id,
                    GenerationDelivery.attempt == previous.attempt,
                )
            )
            if delivery and delivery.delivered_at is None:
                delivery.delivered_at = g.now()
            session.add(
                AuditEvent(kind="master.loudness_reused", subject=f"media:{media.id}")
            )
            return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="loudness",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        state="succeeded",
        phase="Analisi loudness pronta",
        payload={
            **payload,
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
        },
    )
    session.add(job)
    session.flush()
    session.add(AuditEvent(kind="master.loudness_reused", subject=f"media:{media.id}"))
    return job


def enqueue_normalization(session, media: TrackMedia, user_id: int) -> GenerationJob:
    selected_profile = profile()
    analysis = analysis_for(session, media, selected_profile)
    if analysis is None:
        raise archive.ArchiveError("Analizzare prima questa versione master.")
    return _enqueue(
        session,
        media,
        user_id,
        "normalize",
        {"profile": selected_profile, "analysis_key": analysis.key},
    )


def enqueue_remaster_container(session, media: TrackMedia, user_id: int) -> GenerationJob:
    if not container_remaster_eligible(media):
        raise archive.ArchiveError(
            "Rimasterizzazione contenitore non applicabile a questa versione."
        )
    return _enqueue(session, media, user_id, "remaster_24bit", {})


def _json_report(stderr: str) -> dict:
    decoder = json.JSONDecoder()
    for position in range(len(stderr) - 1, -1, -1):
        if stderr[position] != "{":
            continue
        try:
            report, _ = decoder.raw_decode(stderr[position:])
        except json.JSONDecodeError:
            continue
        if "input_i" in report and "input_tp" in report:
            return report
    raise archive.ArchiveError("FFmpeg non ha prodotto una misura loudness valida.")


def measure(path: Path | str, selected_profile: dict | None = None) -> dict:
    selected_profile = selected_profile or profile()
    target = selected_profile["target_lufs"]
    ceiling = selected_profile["true_peak_ceiling_dbtp"]
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "info",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            f"loudnorm=I={target}:LRA={TARGET_LRA}:TP={ceiling}:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise archive.ArchiveError("Analisi loudness FFmpeg fallita.")
    raw = _json_report(result.stderr)
    names = {
        "integrated_lufs": "input_i",
        "true_peak_dbtp": "input_tp",
        "lra_lu": "input_lra",
        "threshold_lufs": "input_thresh",
        "target_offset_db": "target_offset",
    }
    measured: dict = {name: float(raw[key]) for name, key in names.items()}
    if not all(math.isfinite(value) for value in measured.values()):
        raise archive.ArchiveError(
            "Master silenzioso o troppo breve per una misura loudness affidabile."
        )
    tolerance = selected_profile["tolerance_lufs"]
    delta = measured["integrated_lufs"] - target
    measured["loudness_status"] = (
        "in_linea"
        if abs(delta) <= tolerance
        else "piu_alto"
        if delta > 0
        else "piu_basso"
    )
    measured["peak_status"] = (
        "oltre_soglia" if measured["true_peak_dbtp"] > ceiling else "entro_soglia"
    )
    measured["raw"] = raw
    return measured


def analysis_row(media: TrackMedia, selected_profile: dict, measured: dict):
    return MasterLoudnessAnalysis(
        key=analysis_key(media, selected_profile),
        media_id=media.id,
        profile=selected_profile["id"],
        target_lufs=selected_profile["target_lufs"],
        true_peak_ceiling_dbtp=selected_profile["true_peak_ceiling_dbtp"],
        integrated_lufs=measured["integrated_lufs"],
        true_peak_dbtp=measured["true_peak_dbtp"],
        lra_lu=measured["lra_lu"],
        threshold_lufs=measured["threshold_lufs"],
        target_offset_db=measured["target_offset_db"],
        loudness_status=measured["loudness_status"],
        peak_status=measured["peak_status"],
        measured=measured["raw"],
    )


def execute_analysis(factory, job_id: int, token: str, guard) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        media = _validate_master(session.get(TrackMedia, job.source_media_id))
        source_path = archive.media_path(media)
        selected_profile = job.payload["profile"]
        needs_loudness = analysis_for(session, media, selected_profile) is None
        needs_metrics = master_metrics.analysis_for(session, media) is None
    measured = measure(source_path, selected_profile) if needs_loudness else None
    guard.check()
    metrics = master_metrics.measure_or_none(source_path) if needs_metrics else None
    guard.check()
    with factory() as session:
        g.vault_lock(session)
        job = session.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        assert job is not None
        media = session.get(TrackMedia, job.source_media_id)
        if (
            job.token != token
            or job.state != "running"
            or media is None
            or not archive.available(media)
            or media.sha256 != job.payload["source_sha256"]
        ):
            raise Interrupted()
        row = analysis_for(session, media, selected_profile)
        if row is None:
            if measured is None:
                raise Interrupted()
            row = analysis_row(media, selected_profile, measured)
            session.add(row)
        if metrics is not None and master_metrics.analysis_for(session, media) is None:
            session.add(master_metrics.analysis_row(media, metrics))
        job.state, job.phase = "succeeded", "Analisi loudness pronta"
        session.add(
            AuditEvent(
                kind="master.loudness_analyzed",
                subject=f"media:{media.id}",
                detail=(
                    f"job={job.id} lufs={row.integrated_lufs} "
                    f"dbtp={row.true_peak_dbtp} metrics={metrics is not None}"
                ),
            )
        )
        g.touch(session, media.track_id)
        session.commit()


def encoding(media: TrackMedia) -> tuple[str, list[str]]:
    codec = media.technical.get("codec", "")
    if media.content_type == "audio/wav":
        safe = {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_f64le"}
        return ".wav", ["-c:a", codec if codec in safe else "pcm_s24le"]
    if media.content_type == "audio/flac":
        return ".flac", ["-c:a", "flac"]
    if media.content_type == "audio/aiff":
        safe = {"pcm_s16be", "pcm_s24be", "pcm_s32be"}
        return ".aiff", ["-c:a", codec if codec in safe else "pcm_s24be"]
    if media.content_type == "audio/mpeg":
        return ".mp3", ["-c:a", "libmp3lame", "-q:a", "0"]
    if media.content_type == "audio/mp4":
        return ".m4a", ["-c:a", "aac", "-b:a", "320k"]
    if media.content_type == "audio/x-ms-wma":
        return ".wma", ["-c:a", "wmav2", "-b:a", "320k"]
    raise archive.ArchiveError("Formato master non normalizzabile.")


def _second_pass_filter(measured: dict, selected_profile: dict) -> str:
    return (
        f"loudnorm=I={selected_profile['target_lufs']}:LRA={TARGET_LRA}:"
        f"TP={selected_profile['true_peak_ceiling_dbtp']}:"
        f"measured_I={measured['integrated_lufs']}:measured_LRA={measured['lra_lu']}:"
        f"measured_TP={measured['true_peak_dbtp']}:"
        f"measured_thresh={measured['threshold_lufs']}:"
        f"offset={measured['target_offset_db']}:linear=true:print_format=json"
    )


def apply_profile(
    source_path: Path,
    output_path: Path,
    *,
    sample_rate: int,
    encoder: list[str],
    selected_profile: dict | None = None,
) -> dict:
    """Misura e applica il profilo loudness/true-peak a un file audio qualsiasi.

    Condivisa fra il job di normalizzazione (SIP-0024) e la pipeline di
    masterizzazione (SIP-0025): l'output del mastering passa da qui prima di
    diventare una versione consegnabile, invece di un percorso parallelo.
    """
    selected_profile = selected_profile or profile()
    measured = measure(source_path, selected_profile)
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-map_metadata",
            "0",
            "-af",
            _second_pass_filter(measured, selected_profile),
            "-ar",
            str(sample_rate),
            *encoder,
            str(output_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise archive.ArchiveError("Normalizzazione FFmpeg fallita.")
    if output_path.suffix.lower() == ".wav":
        wav_container.ensure_plain(output_path)
    archive.inspect(output_path, "master")
    final = measure(output_path, selected_profile)
    if (
        abs(final["integrated_lufs"] - selected_profile["target_lufs"]) > 0.6
        or final["true_peak_dbtp"] > selected_profile["true_peak_ceiling_dbtp"] + 0.2
    ):
        raise archive.ArchiveError("Output normalizzato fuori dalla tolleranza tecnica.")
    return final


def execute_normalization(factory, job_id: int, token: str, guard, directory: Path):
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = _validate_master(session.get(TrackMedia, job.source_media_id))
        analysis = session.get(MasterLoudnessAnalysis, job.payload["analysis_key"])
        if analysis is None:
            raise archive.ArchiveError("Analisi loudness non più disponibile.")
        selected_profile = job.payload["profile"]
        suffix, encoder = encoding(source)
        sample_rate = int(source.technical.get("sample_rate", 44100))
        source_path = archive.media_path(source)
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        filename = f"{Path(source.original_filename).stem}-spotify-normalized{suffix}"
    output = directory / f"normalized{suffix}"
    measured = apply_profile(
        source_path,
        output,
        sample_rate=sample_rate,
        encoder=encoder,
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
            session.add(analysis_row(output_media, selected_profile, measured))
            if metrics is not None:
                session.add(master_metrics.analysis_row(output_media, metrics))
            job.output_media_id = output_media.id
            job.state, job.phase = "succeeded", "Master normalizzato pronto"
            session.add(
                AuditEvent(
                    kind="master.normalized",
                    subject=f"media:{output_media.id}",
                    detail=(
                        f"job={job.id} source={source.id} "
                        f"target={selected_profile['target_lufs']}"
                    ),
                )
            )
            g.touch(session, track_id)
            session.commit()
        except Exception:
            if output_media:
                from app.services import vault

                vault.destroy(output_media.storage_path)
            raise


def execute_remaster_container(
    factory, job_id: int, token: str, guard, directory: Path
) -> None:
    """Cambia solo il contenitore verso 24-bit, mai il loudness: nessun

    filtro audio applicato, stesso sample rate, stessi campioni. Non
    restituisce risoluzione che il sorgente non aveva gia'; soddisfa solo la
    soglia di contenitore dichiarata da Spotify quando il bit depth reale
    e' sotto soglia.
    """
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = _validate_master(session.get(TrackMedia, job.source_media_id))
        if not container_remaster_eligible(source):
            raise archive.ArchiveError(
                "Rimasterizzazione contenitore non applicabile a questa versione."
            )
        suffix, codec = CONTAINER_24BIT_ENCODING[source.content_type]
        sample_rate = int(source.technical.get("sample_rate", 44100))
        source_path = archive.media_path(source)
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        filename = f"{Path(source.original_filename).stem}-24bit{suffix}"
    output = directory / f"remastered{suffix}"
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-map_metadata",
            "0",
            "-ar",
            str(sample_rate),
            "-c:a",
            codec,
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise archive.ArchiveError("Rimasterizzazione contenitore FFmpeg fallita.")
    if output.suffix.lower() == ".wav":
        wav_container.ensure_plain(output)
    archive.inspect(output, "master")
    guard.check()
    output_media = None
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
            job.output_media_id = output_media.id
            job.state, job.phase = "succeeded", "Master a 24 bit pronto"
            session.add(
                AuditEvent(
                    kind="master.container_remastered",
                    subject=f"media:{output_media.id}",
                    detail=f"job={job.id} source={source.id}",
                )
            )
            g.touch(session, track_id)
            session.commit()
        except Exception:
            if output_media:
                from app.services import vault

                vault.destroy(output_media.storage_path)
            raise


def payload(analysis: MasterLoudnessAnalysis | None) -> dict | None:
    if analysis is None:
        return None
    return {
        "key": analysis.key,
        "profile": analysis.profile,
        "target_lufs": analysis.target_lufs,
        "true_peak_ceiling_dbtp": analysis.true_peak_ceiling_dbtp,
        "integrated_lufs": analysis.integrated_lufs,
        "true_peak_dbtp": analysis.true_peak_dbtp,
        "lra_lu": analysis.lra_lu,
        "loudness_status": analysis.loudness_status,
        "peak_status": analysis.peak_status,
        "created_at": analysis.created_at.isoformat(),
        "source": PROFILE_SOURCE,
    }


def peak_marks(measure: dict | None) -> dict | None:
    """Riferimenti per la forma d'onda del master (SIP-0079).

    La forma d'onda dice *dove* il brano e' piu' alto; la misura dice *quanto*.
    Qui si traduce la misura nella scala della forma d'onda: il tetto di true
    peak e la soglia oltre cui un istante, alzato dal guadagno previsto,
    sforerebbe il tetto. Sono gli istanti che la normalizzazione comprime.

    Il criterio e' quello di loudnorm con `linear=true`: se il picco misurato
    piu' il guadagno supera il tetto, il guadagno costante viene scartato.

    La forma d'onda riporta il picco di campione, non il true peak: il disegno
    non certifica il superamento, indica i punti su cui intervenire.
    """
    if not measure:
        return None
    gain = measure["target_lufs"] - measure["integrated_lufs"]
    ceiling_db = measure["true_peak_ceiling_dbtp"]
    peak_after = measure["true_peak_dbtp"] + gain
    return {
        "gain_db": round(gain, 2),
        # Ampiezze lineari, 1.0 = fondo scala: la stessa scala dell'anteprima.
        "ceiling": round(10 ** (ceiling_db / 20), 4),
        "threshold": round(10 ** ((ceiling_db - gain) / 20), 4),
        "peak_after_dbtp": round(peak_after, 2),
        "compresses": peak_after > ceiling_db,
    }


def backfill_bit_depth(session, *, apply: bool = False, track_id: int | None = None):
    """Plan missing resolution metadata; persist only on explicit apply/commit.

    Probe before acquiring the archive lock. Recheck identity and missingness
    under that lock, so concurrent uploads/deletions cannot restore stale data.
    """
    query = (
        select(TrackMedia)
        .where(TrackMedia.role.in_(("master", "stem")), TrackMedia.deleted_at.is_(None))
        .order_by(TrackMedia.id)
    )
    if track_id is not None:
        query = query.where(TrackMedia.track_id == track_id)
    planned = []
    report = []
    for media in session.scalars(query):
        if media.technical.get("bit_depth") not in (None, 0):
            continue
        row: dict = {"media_id": media.id, "track_id": media.track_id}
        report.append(row)
        try:
            path = archive.media_path(media)
            before = path.stat()
            depth = archive.probe_bit_depth(path)
            if depth is None:
                row["status"] = "unknown"
                continue
            row.update(status="would_update", bit_depth=depth)
            planned.append((media, media.sha256, before, row))
        except (
            archive.ArchiveError,
            OSError,
            subprocess.SubprocessError,
            TimeoutError,
            ValueError,
        ):
            row["status"] = "unavailable_or_unreadable"
    if apply and planned:
        g.vault_lock(session)
        for media, expected_hash, before, row in planned:
            current = session.scalar(
                select(TrackMedia)
                .where(TrackMedia.id == media.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if current is None:
                row["status"] = "changed_during_probe"
                continue
            media = current
            try:
                after = archive.media_path(media).stat()
                same_file = all(
                    getattr(before, field) == getattr(after, field)
                    for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns")
                )
            except (archive.ArchiveError, OSError):
                same_file = False
            if (
                not same_file
                or media.sha256 != expected_hash
                or media.role not in {"master", "stem"}
                or media.track_id != row["track_id"]
                or media.technical.get("bit_depth") not in (None, 0)
                or media.deleted_at is not None
            ):
                row["status"] = "changed_during_probe"
                continue
            media.technical = {**media.technical, "bit_depth": row["bit_depth"]}
            row["status"] = "updated"
            session.add(
                AuditEvent(
                    kind="archive.bit_depth_recovered",
                    subject=f"media:{media.id}",
                    detail=f"bit_depth={row['bit_depth']} actor=maintenance-cli",
                )
            )
    return report
