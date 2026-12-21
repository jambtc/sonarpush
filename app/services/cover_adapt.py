"""Automatic square cover adaptation with author review (SIP-0027).

Deterministic local crop + resize on CPU, never AI reconstruction. The result
never becomes "the" cover on its own: the author must select it explicitly
via `track_archive.select_cover`, the same principle SIP-0024 established
for master versions.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageCms, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, GenerationDelivery, GenerationJob, Track, TrackMedia
from app.services import generation as g
from app.services import process
from app.services import track_archive as archive

TARGET_SIZE = 3000
DEFAULT_RECIPE = {
    "mode": "crop",
    "focal_x": 0.5,
    "focal_y": 0.5,
    "zoom": 1.0,
    "background": "#181b24",
    "renderer": "cover-adapt-v2",
}


class CoverAdaptError(ValueError):
    pass


def _srgb_profile() -> ImageCms.ImageCmsProfile:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))


def _profile_description(profile: ImageCms.ImageCmsProfile) -> str:
    return ImageCms.getProfileDescription(profile).strip().replace("\x00", "")[:120]


def _prepare_srgb(source: Path, destination: Path) -> tuple[int, int, str]:
    """Apply embedded ICC when present, orient pixels, and emit local sRGB."""
    try:
        with Image.open(source) as opened:
            opened.load()
            image = ImageOps.exif_transpose(opened)
            icc = opened.info.get("icc_profile")
            alpha = image.getchannel("A") if "A" in image.getbands() else None
            if image.mode == "P" and "transparency" in image.info:
                image = image.convert("RGBA")
                alpha = image.getchannel("A")
            if icc:
                source_profile = ImageCms.ImageCmsProfile(BytesIO(icc))
                description = (
                    _profile_description(source_profile) or "profilo incorporato"
                )
                converted = ImageCms.profileToProfile(
                    image if image.mode in ("RGB", "CMYK", "L") else image.convert("RGB"),
                    source_profile,
                    _srgb_profile(),
                    outputMode="RGB",
                )
                if converted is None:
                    raise CoverAdaptError("Conversione del profilo colore fallita.")
                status = f"convertito da {description}"
            else:
                converted = image.convert("RGB")
                status = "profilo origine assente; assunto sRGB"
            if alpha is not None:
                converted.putalpha(alpha)
            width, height = converted.size
            converted.save(
                destination,
                format="PNG",
                icc_profile=_srgb_profile().tobytes(),
            )
            return width, height, status
    except (OSError, ImageCms.PyCMSError) as exc:
        raise CoverAdaptError("Profilo colore incorporato non valido.") from exc


def _write_srgb_jpeg(source: Path, destination: Path, background: str) -> None:
    """Flatten transparency, strip private metadata, and embed output sRGB ICC."""
    try:
        with Image.open(source) as opened:
            opened.load()
            if "A" in opened.getbands():
                rgba = opened.convert("RGBA")
                flattened = Image.new("RGB", rgba.size, background)
                flattened.paste(rgba, mask=rgba.getchannel("A"))
            else:
                flattened = opened.convert("RGB")
            flattened.save(
                destination,
                format="JPEG",
                quality=95,
                subsampling=0,
                optimize=True,
                icc_profile=_srgb_profile().tobytes(),
                exif=b"",
            )
    except OSError as exc:
        raise CoverAdaptError("Esportazione JPEG sRGB fallita.") from exc


def _already_conforming(media: TrackMedia, recipe: dict, source: Path) -> bool:
    tech = media.technical
    geometry_matches = (
        media.content_type == "image/jpeg"
        and tech.get("width") == TARGET_SIZE
        and tech.get("height") == TARGET_SIZE
        and recipe == DEFAULT_RECIPE
    )
    if not geometry_matches:
        return False
    try:
        with Image.open(source) as image:
            icc = image.info.get("icc_profile")
            if not icc or image.mode != "RGB" or image.getexif():
                return False
            description = _profile_description(ImageCms.ImageCmsProfile(BytesIO(icc)))
            return "srgb" in description.casefold()
    except (OSError, ImageCms.PyCMSError):
        return False


def enqueue(
    session: Session,
    media: TrackMedia,
    user_id: int,
    recipe: dict | None = None,
    *,
    confirm: bool = False,
) -> GenerationJob:
    allowed = {"cover", "photo"} if confirm else {"cover"}
    if media.role not in allowed or not archive.available(media):
        raise CoverAdaptError("Selezionare una versione copertina disponibile.")

    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role not in allowed or not archive.available(media):
        raise CoverAdaptError("Selezionare una versione copertina disponibile.")

    recipe = {**DEFAULT_RECIPE, **(recipe or {})}
    key = "cover_confirm" if confirm else "cover_adapt"
    request_key = g.digest([key, media.id, media.sha256, recipe])
    selected = None
    if confirm:
        selected = session.scalar(
            select(Track.selected_cover_media_id).where(Track.id == media.track_id)
        )
        active = session.scalar(
            select(GenerationJob)
            .join(TrackMedia, TrackMedia.id == GenerationJob.source_media_id)
            .where(
                TrackMedia.track_id == media.track_id,
                GenerationJob.kind == "cover_adapt",
                GenerationJob.state.in_(g.ACTIVE),
            )
        )
        if active:
            if active.payload.get("request_key") == request_key:
                return active
            raise CoverAdaptError("Attendi la fine dell’adattamento in corso.")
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
        if confirm and previous.state == "succeeded":
            output = session.get(TrackMedia, previous.output_media_id)
            if output is None or output.track_id != media.track_id:
                raise CoverAdaptError("Copertina non disponibile.")
            archive.select_cover(session, output, user_id)
            g.touch(session, media.track_id)
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="cover_adapt",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
            "recipe": recipe,
            "confirm": confirm,
            "previous_cover": selected,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="cover.adapt_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def _progress(factory, job_id: int, phase: str, percent: int) -> None:
    """Fase e percentuale visibili durante l'attesa, senza toccare lo stato."""
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        if job is None or job.state != "running":
            return
        job.phase = phase
        job.payload = {**job.payload, "progress_percent": percent}
        session.commit()


def _confirm(session: Session, job: GenerationJob, cover: TrackMedia) -> None:
    if not job.payload.get("confirm"):
        return
    selected = session.scalar(
        select(Track.selected_cover_media_id).where(Track.id == cover.track_id)
    )
    if selected != job.payload.get("previous_cover"):
        raise CoverAdaptError("Copertina cambiata nel frattempo. Ripeti la conferma.")
    archive.select_cover(session, cover, job.payload["uploader_id"])


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if source is None or not archive.available(source):
            raise CoverAdaptError("Copertina di partenza non più disponibile.")
        recipe = {**DEFAULT_RECIPE, **job.payload.get("recipe", {})}
        source_path = archive.media_path(source)
        if source.role == "cover" and _already_conforming(source, recipe, source_path):
            g.vault_lock(session)
            session.refresh(job, with_for_update=True)
            if job.token != token or job.state != "running":
                raise Interrupted()
            _confirm(session, job, source)
            # Gia' conforme: nessuna nuova versione, la proposta e' il file stesso.
            job.output_media_id = source.id
            job.state, job.phase = "succeeded", "Copertina già conforme"
            job.payload = {**job.payload, "progress_percent": 100}
            session.add(
                AuditEvent(
                    kind="cover.adapt_skipped",
                    subject=f"media:{source.id}",
                    detail=f"job={job.id}",
                )
            )
            g.touch(session, source.track_id)
            session.commit()
            return
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        filename = f"{Path(source.original_filename).stem}-3000x3000.jpg"
        focal_x = recipe["focal_x"]
        focal_y = recipe["focal_y"]
        job.phase = "Preparazione immagine"
        job.payload = {**job.payload, "progress_percent": 10}
        session.commit()

    prepared = directory / "cover-source-srgb.png"
    width, height, color_status = _prepare_srgb(source_path, prepared)
    side = max(1, round(min(width, height) / recipe["zoom"]))
    x = max(0, min(width - side, round(focal_x * width - side / 2)))
    y = max(0, min(height - side, round(focal_y * height - side / 2)))
    if recipe["mode"] == "contain":
        color = recipe["background"].removeprefix("#")
        video_filter = (
            f"scale={TARGET_SIZE}:{TARGET_SIZE}:force_original_aspect_ratio=decrease:"
            f"flags=lanczos,pad={TARGET_SIZE}:{TARGET_SIZE}:(ow-iw)/2:(oh-ih)/2:"
            f"color=0x{color}"
        )
        useful_size = min(width, height)
    else:
        video_filter = (
            f"crop={side}:{side}:{x}:{y},"
            f"scale={TARGET_SIZE}:{TARGET_SIZE}:flags=lanczos"
        )
        useful_size = side

    _progress(factory, job_id, "Ritaglio e ridimensionamento", 45)
    rendered = directory / "cover-3000.png"
    output = directory / "cover-3000.jpg"
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-i",
            str(prepared),
            "-map_metadata",
            "-1",
            "-vf",
            video_filter,
            "-frames:v",
            "1",
            str(rendered),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise CoverAdaptError("Adattamento FFmpeg fallito.")
    _progress(factory, job_id, "Conversione colore", 80)
    _write_srgb_jpeg(rendered, output, recipe["background"])
    # Nessuna pre-validazione qui: `archive.store()` valida gia' da sola sulla
    # sua copia senza estensione. Chiamare `inspect()` su un file .jpg diretto
    # incappa nell'euristica di durata di ffprobe per `image2` (stesso difetto
    # gia' documentato in photo_edit.py), che assegna una durata spuria non
    # zero a un singolo frame e lo respinge come se fosse un video.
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
                    "cover",
                    stream,
                    filename,
                    source_media_id=source.id,
                )
            output_media.technical = {
                **output_media.technical,
                "cover_recipe": recipe,
                "cover_source_width": width,
                "cover_source_height": height,
                "color_profile": (
                    f"sRGB IEC61966-2.1; {color_status}; ICC incorporato; "
                    "metadati origine rimossi"
                ),
            }
            if useful_size < TARGET_SIZE:
                output_media.technical = {
                    **output_media.technical,
                    "cover_upscale_warning": (
                        f"Porzione utile della sorgente {useful_size}px, sotto "
                        f"i {TARGET_SIZE}x{TARGET_SIZE} target: l'adattamento "
                        "ingrandisce, verifica nitidezza."
                    ),
                }
            session.flush()
            _confirm(session, job, output_media)
            job.output_media_id = output_media.id
            job.state, job.phase = "succeeded", "Copertina adattata pronta"
            job.payload = {**job.payload, "progress_percent": 100}
            session.add(
                AuditEvent(
                    kind="cover.adapted",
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
