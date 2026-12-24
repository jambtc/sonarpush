"""Preset-based graphic EQ mastering: fixed DSP chain, no reference track
(SIP-0030).

Distinct from SIP-0025 (reference-based) and SIP-0028 (stem separation):
a fixed high-pass plus seven bands the author drives directly or via a
saved preset, feeding into the same loudness/true-peak profile already
verified for SIP-0024 — not a second limiter reinvented here.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    AuditEvent,
    EqPreset,
    GenerationDelivery,
    GenerationJob,
    TrackMedia,
)
from app.services import generation as g
from app.services import loudness, master_metrics, process
from app.services import track_archive as archive

GAIN_MIN, GAIN_MAX = -12.0, 12.0
HPF_FREQUENCY = 30

# (chiave, etichetta, frequenza centrale Hz, tipo filtro). Ordine fisso: e'
# anche l'ordine di applicazione della catena.
#
# Dieci bande alle frequenze preferite per i filtri a banda d'ottava
# (IEC 61260-1 / ANSI S1.11), che e' la scala di ogni equalizzatore grafico.
# Le due estreme restano shelf: sotto i 31 Hz e sopra i 16 kHz non c'e'
# materiale da modellare, c'e' un limite oltre il quale si alza o si abbassa
# tutto il resto (SIP-0044).
BANDS = (
    ("hz31", "31 Hz", 31, "shelf_low"),
    ("hz63", "63 Hz", 63, "bell"),
    ("hz125", "125 Hz", 125, "bell"),
    ("hz250", "250 Hz", 250, "bell"),
    ("hz500", "500 Hz", 500, "bell"),
    ("hz1k", "1 kHz", 1000, "bell"),
    ("hz2k", "2 kHz", 2000, "bell"),
    ("hz4k", "4 kHz", 4000, "bell"),
    ("hz8k", "8 kHz", 8000, "bell"),
    ("hz16k", "16 kHz", 16000, "shelf_high"),
)
BAND_KEYS = tuple(key for key, *_ in BANDS)

class EqMasteringError(ValueError):
    pass


def enabled() -> bool:
    return get_settings().sp_eq_mastering_enabled


def _validate_gains(gains: dict) -> dict[str, float]:
    if set(gains) != set(BAND_KEYS):
        raise EqMasteringError(
            f"Servono tutte e {len(BAND_KEYS)} le bande, nessuna in più."
        )
    cleaned = {}
    for key in BAND_KEYS:
        value = gains[key]
        if not isinstance(value, int | float) or not GAIN_MIN <= value <= GAIN_MAX:
            raise EqMasteringError(
                f"Banda '{key}' fuori dall'intervallo {GAIN_MIN:.0f}..{GAIN_MAX:.0f} dB."
            )
        cleaned[key] = float(value)
    return cleaned


def filter_chain(gains: dict[str, float], denoise: bool = False) -> str:
    """Costruisce la catena FFmpeg: HPF fisso poi le sette bande in ordine."""
    parts = ["afftdn=nr=6:nf=-50:tn=0:gs=8"] if denoise else []
    parts.append(f"highpass=f={HPF_FREQUENCY}:poles=2")
    for key, _label, freq, kind in BANDS:
        gain = gains[key]
        if kind == "shelf_low":
            parts.append(f"bass=f={freq}:g={gain}")
        elif kind == "shelf_high":
            parts.append(f"treble=f={freq}:g={gain}")
        else:
            parts.append(f"equalizer=f={freq}:width_type=o:width=1:g={gain}")
    return ",".join(parts)


def presets_for(session: Session, user_id: int) -> list[dict]:
    """Le regolazioni salvate da questo autore, nessun'altra (SIP-0050)."""
    rows = session.scalars(
        select(EqPreset).where(EqPreset.owner_id == user_id).order_by(EqPreset.name)
    )
    return [{"id": row.id, "name": row.name, "gains": row.gains} for row in rows]


def save_preset(session: Session, user_id: int, name: str, gains: dict) -> dict:
    """Salva o sovrascrive una regolazione.

    Lo stesso nome sovrascrive: si sta salvando la stessa regolazione dopo
    averla ritoccata, e accumulare copie numerate sarebbe un elenco che
    invecchia male.
    """
    cleaned_name = " ".join((name or "").split())[:80]
    if not cleaned_name:
        raise EqMasteringError("Il preset ha bisogno di un nome.")
    cleaned = _validate_gains(gains)
    row = session.scalar(
        select(EqPreset).where(
            EqPreset.owner_id == user_id, EqPreset.name == cleaned_name
        )
    )
    if row is None:
        row = EqPreset(owner_id=user_id, name=cleaned_name, gains=cleaned)
        session.add(row)
    else:
        row.gains = cleaned
    session.flush()
    return {"id": row.id, "name": row.name, "gains": row.gains}


def delete_preset(session: Session, user_id: int, preset_id: int) -> bool:
    """Un preset altrui non si cancella e non si distingue da uno inesistente."""
    row = session.scalar(
        select(EqPreset).where(EqPreset.id == preset_id, EqPreset.owner_id == user_id)
    )
    if row is None:
        return False
    session.delete(row)
    return True


def enqueue(
    session: Session, media: TrackMedia, user_id: int, gains: dict, denoise: bool = False
) -> GenerationJob:
    if not enabled():
        raise EqMasteringError("Equalizzatore grafico non abilitato.")
    if media.role != "master" or not archive.available(media):
        raise EqMasteringError("Selezionare una versione master disponibile.")
    cleaned = _validate_gains(gains)
    if not isinstance(denoise, bool):
        raise EqMasteringError("Antifruscio deve essere acceso o spento.")

    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "master" or not archive.available(media):
        raise EqMasteringError("Selezionare una versione master disponibile.")

    selected_profile = loudness.profile()
    request_parts = ["eq_master", media.id, media.sha256, cleaned]
    if denoise:
        request_parts.append({"denoise": "gentle-v1"})
    request_key = g.digest(request_parts)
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
            and archive.available(session.get(TrackMedia, previous.output_media_id))
        )
    ):
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="eq_master",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "gains": cleaned,
            "denoise": denoise,
            "profile": selected_profile,
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="master.eq_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if source is None or not archive.available(source):
            raise EqMasteringError("Master di partenza non più disponibile.")
        gains = job.payload["gains"]
        denoise = job.payload.get("denoise", False) is True
        selected_profile = job.payload["profile"]
        suffix, encoder = loudness.encoding(source)
        sample_rate = int(source.technical.get("sample_rate", 44100))
        source_path = archive.media_path(source)
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        filename = f"{Path(source.original_filename).stem}-eq.{suffix.lstrip('.')}"

    raw = directory / f"eq-raw{suffix}"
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
            filter_chain(gains, denoise),
            "-ar",
            str(sample_rate),
            *encoder,
            str(raw),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise EqMasteringError("Equalizzazione FFmpeg fallita.")
    guard.check()

    # Stesso profilo loudness/true-peak gia' verificato in SIP-0024, non un
    # secondo limiter reinventato: l'equalizzazione precede la normalizzazione.
    output = directory / f"eq-normalized{suffix}"
    measured = loudness.apply_profile(
        raw,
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
            session.add(loudness.analysis_row(output_media, selected_profile, measured))
            if metrics is not None:
                session.add(master_metrics.analysis_row(output_media, metrics))
            job.output_media_id = output_media.id
            job.state, job.phase = "succeeded", "Master equalizzato pronto"
            session.add(
                AuditEvent(
                    kind="master.eq_applied",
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
