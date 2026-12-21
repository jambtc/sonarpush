"""Deterministic local promotional video renderer (SIP-0060)."""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent, GenerationDelivery, GenerationJob, Track, TrackMedia
from app.services import audio as audio_tools
from app.services import generation as g
from app.services import media_metadata, mp3_export, process
from app.services import track_archive as archive

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
MIN_DURATION = 6.0
MAX_DURATION = 15.0
GRADIENTS = {
    "spotify": ("1ED760", "0B8F55"),
    "sunset": ("FF8A00", "E52E71"),
    "violet": ("7C3AED", "DB2777"),
    "ocean": ("06B6D4", "2563EB"),
}


class PromoVideoError(ValueError):
    pass


def _dimensions() -> tuple[int, int]:
    try:
        width, height = (
            int(part) for part in get_settings().sp_promo_video_resolution.split("x")
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise PromoVideoError("Risoluzione promozionale non valida.") from exc
    if (width, height) not in {(720, 1280), (1080, 1920)}:
        raise PromoVideoError("Risoluzione promozionale non consentita.")
    return width, height


def _duration(audio: TrackMedia, start: float, requested: int) -> float:
    total = float(audio.technical.get("duration") or 0)
    if requested < MIN_DURATION or requested > MAX_DURATION:
        raise PromoVideoError("La durata deve essere compresa tra 6 e 15 secondi.")
    if start < 0 or total - start < requested:
        raise PromoVideoError(
            f"Scegli un punto con almeno {requested} secondi disponibili."
        )
    return float(requested)


def enqueue(
    session: Session,
    track: Track,
    audio: TrackMedia,
    image: TrackMedia | None,
    background: TrackMedia | None,
    start: float,
    duration: int,
    gradient: str,
    cta_text: str,
    user_id: int,
    *,
    youtube: bool = False,
    show_title: bool = True,
    overlay_title: str | None = None,
    background_blur: int = 28,
    color: str = "#FFFFFF",
    canvas: TrackMedia | None = None,
    final_image: TrackMedia | None = None,
    sequence: str | None = None,
) -> GenerationJob:
    if not isinstance(background_blur, int) or not 0 <= background_blur <= 60:
        raise PromoVideoError("Sfocatura non valida: scegli da 0 a 60.")
    g.vault_lock(session)
    if (
        track.selected_master_media_id != audio.id
        or audio.track_id != track.id
        or audio.role != "master"
        or not archive.available(audio)
    ):
        raise PromoVideoError("Seleziona prima un master disponibile del brano.")
    canvas_only = False
    if youtube:
        sequence = sequence or ("image_canvas_image" if canvas else "images")
        if sequence not in {
            "single",
            "image_canvas",
            "canvas_image",
            "image_canvas_image",
            "images",
        }:
            raise PromoVideoError("Sequenza video non valida.")
        if sequence == "single" and (
            (image is None) == (canvas is None) or final_image is not None
        ):
            raise PromoVideoError(
                "Una scena richiede una sola immagine oppure un Canvas."
            )
        if (
            sequence in {"image_canvas", "canvas_image", "image_canvas_image"}
            and canvas is None
        ):
            raise PromoVideoError("Seleziona un Canvas per questa sequenza.")
        if sequence == "canvas_image" and (image is not None or final_image is None):
            raise PromoVideoError(
                "Canvas → Immagine richiede un Canvas e una immagine finale."
            )
        if sequence == "image_canvas" and final_image is not None:
            raise PromoVideoError("Immagine → Canvas non prevede una immagine finale.")
        canvas_only = sequence == "single" and canvas is not None
    image_optional = youtube and (canvas_only or sequence == "canvas_image")
    if (not image_optional or image is not None) and (
        image is None
        or (
            image.track_id != track.id
            or image.role
            not in (
                {"photo", "cover"} if youtube else {"photo", "cover", "video", "canvas"}
            )
            or not image.content_type.startswith(
                ("image/", "video/") if not youtube else "image/"
            )
            or not archive.available(image)
        )
    ):
        raise PromoVideoError("Seleziona un elemento centrale disponibile del brano.")
    if background is not None and (
        background.track_id != track.id
        or background.role not in {"photo", "cover"}
        or not background.content_type.startswith("image/")
        or not archive.available(background)
    ):
        raise PromoVideoError("Seleziona uno sfondo disponibile del brano.")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise PromoVideoError("Colore non valido.")
    if gradient not in GRADIENTS:
        raise PromoVideoError("Gradiente non valido.")
    cta_text = cta_text.strip()
    if not cta_text and not youtube:
        raise PromoVideoError("Scrivi il testo del pulsante.")
    if youtube:
        render_duration = float(audio.technical.get("duration") or 0)
        if not math.isfinite(render_duration) or not 0 < render_duration < 18000:
            raise PromoVideoError("Durata del master non disponibile o non consentita.")
        start = 0
        width, height = 1920, 1080
    else:
        render_duration = _duration(audio, start, duration)
        width, height = _dimensions()
    for extra, roles, label in (
        (canvas, {"canvas", "video"}, "Video / Canvas"),
        (final_image, {"photo", "cover"}, "Immagine finale"),
    ):
        if extra is not None and (
            not youtube
            or extra.track_id != track.id
            or extra.role not in roles
            or not archive.available(extra)
            or not extra.content_type.startswith(
                "video/" if extra is canvas else "image/"
            )
        ):
            raise PromoVideoError(f"{label} non disponibile per questo brano.")
    canvas_start = 15 if sequence in {"image_canvas", "image_canvas_image"} else 0
    canvas_end = (
        render_duration - 10
        if sequence in {"canvas_image", "image_canvas_image"}
        else render_duration
    )
    if canvas is not None and canvas_end <= canvas_start:
        minimum = canvas_start + (
            10 if sequence in {"canvas_image", "image_canvas_image"} else 0
        )
        raise PromoVideoError(
            f"Questa sequenza richiede un brano più lungo di {minimum} secondi."
        )
    kind = "youtube_video" if youtube else "promo_video"
    payload: dict = {
        "audio_sha256": audio.sha256,
        "image_id": image.id if image else None,
        "image_sha256": image.sha256 if image else None,
        "background_image_id": background.id if background else None,
        "background_image_sha256": background.sha256 if background else None,
        "start": round(start, 3),
        "duration": round(render_duration, 3),
        "gradient": gradient,
        "background_blur": background_blur,
        "cta_text": cta_text[:40],
        "width": width,
        "height": height,
        "artist": str((track.catalog or {}).get("artist") or "Artista")[:100],
        "title": track.title[: 255 if youtube else 100],
        "uploader_id": user_id,
    }
    if not youtube and overlay_title is not None:
        payload["title"] = payload["overlay_title"] = overlay_title.strip()
    if not youtube and image is not None and image.role in {"video", "canvas"}:
        payload["visual_video"] = True
        payload["visual_size"] = _canvas_size(image, round(760 * width / 1080))
    if youtube:
        if overlay_title is not None and len(overlay_title) > 255:
            raise PromoVideoError("Titolo video troppo lungo.")
        display_title = (
            overlay_title.strip() if overlay_title is not None else track.title[:255]
        )
        payload.update(
            title=display_title,
            show_title=show_title and bool(display_title),
            color=color.upper(),
            youtube=True,
            track_title=track.title,
            canvas_only=canvas_only,
            sequence=sequence,
            canvas_start=canvas_start,
            canvas_end=canvas_end,
            canvas_size=_canvas_size(canvas) if canvas else None,
            canvas_id=canvas.id if canvas else None,
            canvas_sha256=canvas.sha256 if canvas else None,
            final_image_id=final_image.id if final_image else None,
            final_image_sha256=final_image.sha256 if final_image else None,
        )
    request_key = g.digest([kind, track.id, payload])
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
    payload["request_key"] = request_key
    job = GenerationJob(
        campaign_id=g.material_campaign(session, track.id).id,
        source_media_id=audio.id,
        kind=kind,
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload=payload,
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind=f"{kind}.queued", subject=f"job:{job.id}"))
    g.touch(session, track.id)
    return job


def _progress(factory, job_id: int, phase: str, percent: int) -> None:
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        if job is None or job.state != "running":
            return
        job.phase = phase
        job.payload = {**job.payload, "progress_percent": percent}
        session.commit()


def _write_text(directory: Path, name: str, value: str) -> Path:
    path = directory / name
    path.write_text(value.replace("\x00", " ").strip(), encoding="utf-8")
    return path


def _write_gradient(directory: Path, payload: dict) -> Path:
    """Crea la CTA senza dipendere dal filtro FFmpeg `gradients` opzionale."""
    scale = payload["width"] / 1080
    width, height = round(720 * scale), round(120 * scale)
    colors = GRADIENTS[payload["gradient"]]
    start = tuple(int(colors[0][index : index + 2], 16) for index in (0, 2, 4))
    end = tuple(int(colors[1][index : index + 2], 16) for index in (0, 2, 4))
    pixels = []
    for y in range(height):
        for x in range(width):
            ratio = ((x / max(1, width - 1)) + (y / max(1, height - 1))) / 2
            pixels.append(
                tuple(round(a + (b - a) * ratio) for a, b in zip(start, end, strict=True))
            )
    image = Image.new("RGB", (width, height))
    image.putdata(pixels)
    path = directory / "cta-gradient.png"
    image.save(path, format="PNG")
    return path


def _filter(
    payload: dict,
    artist_file: Path,
    title_file: Path,
    cta_file: Path,
    envelope: list[float],
) -> str:
    width, height = payload["width"], payload["height"]
    scale = width / 1080
    cover_size = round(760 * scale)
    cover_w, cover_h = payload.get("visual_size", [cover_size, cover_size])
    cover_x = (width - cover_w) // 2
    cover_y = round(330 * scale) + (cover_size - cover_h) // 2
    spectrum_h = round(190 * scale)
    spectrum_y = round(1290 * scale)
    artist_size = max(28, round(48 * scale))
    title_size = max(30, round((52 if len(payload["title"]) < 28 else 40) * scale))
    artist_y = round(205 * scale)
    title_y = round(330 * scale) + cover_size + round(45 * scale)
    cta_x, cta_y = round(180 * scale), round(1630 * scale)
    cta_w, cta_h = round(720 * scale), round(120 * scale)
    gradient = GRADIENTS[payload["gradient"]]
    duration = payload["duration"]
    filters = ["[0:a]asplit=2[aout][spectrumin]"]
    if payload.get("background_image_id"):
        filters.append(
            f"[2:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma={payload.get('background_blur', 28)},"
            "eq=brightness=-0.48:saturation=.7[bg]"
        )
    else:
        filters.append(f"color=c=0x050505:s={width}x{height}:r=25:d={duration}[bg]")
    gradient_input = 3 if payload.get("background_image_id") else 2
    if payload.get("visual_video"):
        filters.append(f"[1:v]fps=25,scale={cover_w}:{cover_h},setsar=1[cover]")
    else:
        filters.append(
            f"[1:v]scale={cover_size}:{cover_size}:force_original_aspect_ratio=increase,crop={cover_size}:{cover_size}[cover]"
        )
    filters.append(f"[{gradient_input}:v]scale={cta_w}:{cta_h}[cta]")
    bordered = "[bg]"
    frame_duration = 1 / 5
    for index, energy in enumerate(envelope):
        thickness = max(2, round((5 + 15 * energy) * scale))
        begin, end = index * frame_duration, (index + 1) * frame_duration
        next_label = f"border{index}"
        filters.append(
            f"{bordered}drawbox=x={cover_x - thickness}:y={cover_y - thickness}:"
            f"w={cover_w + thickness * 2}:h={cover_h + thickness * 2}:"
            f"color=0x{gradient[0]}@0.95:t={thickness}:"
            f"enable='between(t,{begin:.3f},{end:.3f})'[{next_label}]"
        )
        bordered = f"[{next_label}]"
    filters.extend(
        (
            f"{bordered}[cover]overlay={cover_x}:{cover_y}[withcover]",
            f"[spectrumin]showfreqs=s={round(900 * scale)}x{spectrum_h}:mode=bar:"
            f"ascale=cbrt:fscale=log:cmode=combined:colors=0x{gradient[0]}[spectrum]",
            f"[withcover][spectrum]overlay=(W-w)/2:{spectrum_y}[withspectrum]",
            f"[withspectrum][cta]overlay={cta_x}:{cta_y}[withcta]",
            f"[withcta]drawtext=fontfile={FONT_PATH}:textfile='{artist_file}':"
            f"fontcolor=white:fontsize={artist_size}:x=(w-text_w)/2:y={artist_y}:"
            "expansion=none,"
            f"drawtext=fontfile={FONT_PATH}:textfile='{title_file}':fontcolor=white:"
            f"fontsize={title_size}:x=(w-text_w)/2:y={title_y}:expansion=none,"
            f"drawtext=fontfile={FONT_PATH}:textfile='{cta_file}':fontcolor=white:"
            f"fontsize={round(38 * scale)}:x=(w-text_w)/2:y={cta_y + round(36 * scale)}:"
            "expansion=none[v]",
        )
    )
    return ";".join(filters)


def _canvas_size(media: TrackMedia, bound: int = 680) -> list[int]:
    width, height = (
        int(media.technical.get("width") or 0),
        int(media.technical.get("height") or 0),
    )
    if width <= 0 or height <= 0:
        raise PromoVideoError("Dimensioni del video non disponibili.")
    display_width, display_height = float(width), float(height)
    if media.role == "video":
        # Normal uploads may carry a phone rotation matrix, unlike Canvas.
        probe = process.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=sample_aspect_ratio:stream_side_data=rotation",
                "-of",
                "json",
                str(archive.media_path(media)),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        try:
            stream = json.loads(probe.stdout)["streams"][0]
            sar = stream.get("sample_aspect_ratio", "1:1")
            if sar not in {"N/A", "0:1"}:
                num, den = sar.split(":")
                display_width *= float(num) / float(den)
            rotation = next(
                (
                    float(row["rotation"])
                    for row in stream.get("side_data_list", [])
                    if "rotation" in row
                ),
                0,
            )
            if round(abs(rotation)) % 180 == 90:
                display_width, display_height = display_height, display_width
            if probe.returncode or not all(
                math.isfinite(value) and value > 0
                for value in (display_width, display_height)
            ):
                raise ValueError
        except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError) as exc:
            raise PromoVideoError("Orientamento del video non disponibile.") from exc
    ratio = bound / max(display_width, display_height)
    return [
        max(2, int(display_width * ratio) // 2 * 2),
        max(2, int(display_height * ratio) // 2 * 2),
    ]


def _youtube_frame(
    directory: Path,
    image_path: Path | None,
    background_path: Path | None,
    payload: dict,
    *,
    filename: str = "youtube-frame.png",
) -> Path:
    """Rasterize text and static images once, preserving image proportions."""
    canvas = Image.new("RGB", (1920, 1080), "black")
    if background_path:
        with Image.open(background_path) as source:
            background = ImageOps.fit(
                ImageOps.exif_transpose(source).convert("RGB"), canvas.size
            )
        background = ImageEnhance.Brightness(
            background.filter(
                ImageFilter.GaussianBlur(payload.get("background_blur", 28))
            )
        ).enhance(0.3)
        canvas.paste(background)
    if image_path is not None:
        with Image.open(image_path) as source:
            photo = ImageOps.contain(
                ImageOps.exif_transpose(source).convert("RGB"), (680, 680)
            )
        canvas.paste(photo, ((1920 - photo.width) // 2, 120 + (680 - photo.height) // 2))
    draw = ImageDraw.Draw(canvas)
    values = [(payload["artist"], 40, 48)]
    if payload["show_title"]:
        values.append((payload["title"], 840, 52))
    for text, y, size in values:
        text = " ".join(text.split())
        font = ImageFont.truetype(FONT_PATH, size)
        while draw.textlength(text, font=font) > 1760 and size > 10:
            size -= 1
            font = ImageFont.truetype(FONT_PATH, size)
        draw.text((960, y), text, font=font, fill=payload["color"], anchor="mt")
    path = directory / filename
    canvas.save(path)
    return path


def _youtube_filter(directory: Path, payload: dict, envelope: list[float]) -> str:
    # Runtime commands keep the graph constant-size for a full song.
    commands = directory / "border-commands.txt"
    targets = ["pulse", "canvaspulse"] if payload.get("canvas_id") else ["pulse"]
    commands.write_text(
        "\n".join(
            f"{index / 5:.3f} drawbox@{target} t {4 + round(14 * energy)};"
            for index, energy in enumerate(envelope or [0])
            for target in targets
        ),
        encoding="ascii",
    )
    color = payload["color"].replace("#", "0x")
    visual = "[base]"
    filters = ["[0:a]asplit=2[aout][spectrumin]", f"[1:v]sendcmd=f='{commands}'[base]"]
    duration = float(payload.get("duration", 0))
    if payload.get("final_image_id"):
        filters.append(
            f"{visual}[2:v]overlay=0:0:"
            f"enable='gte(t,{max(0, duration - 10):.3f})'[ending]"
        )
        visual = "[ending]"
    border_enable = ""
    if payload.get("canvas_id"):
        start = float(
            payload.get("canvas_start", 0 if payload.get("canvas_only") else 15)
        )
        end = float(
            payload.get(
                "canvas_end", duration if payload.get("canvas_only") else duration - 10
            )
        )
        index = 3 if payload.get("final_image_id") else 2
        window = f"gte(t,{start:.3f})*lt(t,{end:.3f})"
        if start > 0:
            filters.append(f"{visual}[{index}:v]overlay=0:0:enable='{window}'[empty]")
            visual = "[empty]"
            index += 1
        width, height = payload["canvas_size"]
        x, y = (1920 - width) // 2, 120 + (680 - height) // 2
        length = end - start
        filters.append(
            f"[{index}:v]fps=25,scale={width}:{height},setsar=1,"
            f"trim=duration={length:.3f},setpts=PTS-STARTPTS+{start}/TB[loop]"
        )
        filters.append(
            f"{visual}[loop]overlay={x}:{y}:eof_action=pass:enable='{window}'[middle]"
        )
        filters.append(
            f"[middle]drawbox@canvaspulse=x={x-12}:y={y-12}:w={width+24}:h={height+24}:"
            f"color={color}:t=4:enable='{window}'[canvasframed]"
        )
        visual = "[canvasframed]"
        border_enable = f":enable='not({window})'"
    filters.extend(
        [
            f"{visual}drawbox@pulse=x=608:y=108:w=704:h=704:color={color}:t=4{border_enable}[framed]",
            f"[spectrumin]showfreqs=s=1200x110:mode=bar:ascale=cbrt:"
            f"fscale=log:cmode=combined:colors={color}[spectrum]",
            "[framed][spectrum]overlay=360:930:shortest=1[v]",
        ]
    )
    return ";".join(filters)


def _youtube_extras(
    session: Session, track_id: int, payload: dict
) -> dict[str, TrackMedia]:
    """Revalidate optional sources before rendering and before archiving."""
    result = {}
    for key, roles in (
        ("canvas", {"canvas", "video"}),
        ("final_image", {"photo", "cover"}),
    ):
        if not payload.get(f"{key}_id"):
            continue
        media = session.get(TrackMedia, payload[f"{key}_id"])
        if (
            media is None
            or media.track_id != track_id
            or media.role not in roles
            or not archive.available(media)
            or media.sha256 != payload.get(f"{key}_sha256")
        ):
            raise PromoVideoError(
                "Video centrale o immagine finale cambiati. Genera di nuovo il video."
            )
        result[key] = media
    return result


def _reported_percent(progress_file: Path, duration: float) -> int | None:
    try:
        values = re.findall(r"out_time_(?:ms|us)=(\d+)", progress_file.read_text())
        if not values:
            return None
        return min(88, 25 + int(int(values[-1]) / (duration * 1_000_000) * 63))
    except (OSError, ValueError, ZeroDivisionError):
        return None


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        audio = session.get(TrackMedia, job.source_media_id)
        image = (
            session.get(TrackMedia, job.payload["image_id"])
            if job.payload.get("image_id")
            else None
        )
        canvas_only = job.kind == "youtube_video" and job.payload.get(
            "canvas_only", False
        )
        background = (
            session.get(TrackMedia, job.payload["background_image_id"])
            if job.payload.get("background_image_id")
            else None
        )
        image_optional = canvas_only or job.payload.get("sequence") == "canvas_image"
        if audio is None or (image is None and not image_optional):
            raise PromoVideoError("Materiali non più disponibili.")
        if (
            not archive.available(audio)
            or (image is not None and not archive.available(image))
            or (background is not None and not archive.available(background))
        ):
            raise PromoVideoError("Materiali non più disponibili.")
        if (image is not None and image.track_id != audio.track_id) or (
            background is not None and background.track_id != audio.track_id
        ):
            raise PromoVideoError("I materiali non appartengono allo stesso brano.")
        payload = dict(job.payload)
        youtube = job.kind == "youtube_video"
        extras = _youtube_extras(session, audio.track_id, payload) if youtube else {}
        extra_paths = {key: archive.media_path(media) for key, media in extras.items()}
        if "canvas" in extras:
            payload["canvas_size"] = _canvas_size(extras["canvas"])
        if (
            audio.sha256 != payload["audio_sha256"]
            or (image is not None and image.sha256 != payload["image_sha256"])
            or (
                background is not None
                and background.sha256 != payload["background_image_sha256"]
            )
        ):
            raise PromoVideoError("Materiali cambiati. Genera di nuovo il video.")
        audio_path = archive.media_path(audio)
        image_path = archive.media_path(image) if image else None
        background_path = archive.media_path(background) if background else None
        track_id = audio.track_id
        source_id = audio.id
        user_id = payload["uploader_id"]
        job.phase = "Preparazione composizione"
        job.payload = {**job.payload, "progress_percent": 10}
        session.commit()

    if youtube:
        frame_path = _youtube_frame(directory, image_path, background_path, payload)
        if (
            "canvas" in extra_paths
            and float(payload.get("canvas_start", 0 if canvas_only else 15)) > 0
        ):
            middle_frame = _youtube_frame(
                directory, None, background_path, payload, filename="youtube-middle.png"
            )
        if "final_image" in extra_paths:
            final_frame = _youtube_frame(
                directory,
                extra_paths["final_image"],
                background_path,
                payload,
                filename="youtube-final.png",
            )
    else:
        artist_file = _write_text(directory, "artist.txt", payload["artist"])
        title_file = _write_text(directory, "title.txt", payload["title"])
        cta_file = _write_text(directory, "cta.txt", payload["cta_text"])
        gradient_path = _write_gradient(directory, payload)
    envelope = audio_tools.energy_envelope(
        audio_path, payload["start"], payload["duration"], hz=5
    )
    if not envelope:
        envelope = [0.0] * max(1, round(payload["duration"] * 5))
    progress_file = directory / "ffmpeg-progress.txt"
    output = directory / "promo-video.mp4"
    _progress(factory, job_id, "Rendering video", 25)
    last_update = 0.0

    def report(_: float) -> None:
        nonlocal last_update
        now = time.monotonic()
        if now - last_update < 1:
            return
        percent = _reported_percent(progress_file, payload["duration"])
        if percent is not None:
            _progress(factory, job_id, "Rendering video", percent)
        last_update = now

    command = [
        "ffmpeg",
        "-protocol_whitelist",
        "file,pipe",
        "-filter_complex_threads",
        "1",
        "-y",
        "-hide_banner",
        "-nostats",
        "-ss",
        f"{payload['start']:.3f}",
        "-t",
        f"{payload['duration']:.3f}",
        "-i",
        str(audio_path),
        "-stream_loop" if payload.get("visual_video") else "-loop",
        "-1" if payload.get("visual_video") else "1",
        "-i",
        str(frame_path if youtube else image_path),
    ]
    if youtube:
        if "final_image" in extra_paths:
            command.extend(["-loop", "1", "-i", str(final_frame)])
        if (
            "canvas" in extra_paths
            and float(payload.get("canvas_start", 0 if canvas_only else 15)) > 0
        ):
            command.extend(["-loop", "1", "-i", str(middle_frame)])
        if "canvas" in extra_paths:
            command.extend(["-stream_loop", "-1", "-i", str(extra_paths["canvas"])])
    if background_path and not youtube:
        command.extend(["-loop", "1", "-i", str(background_path)])
    if not youtube:
        command.extend(["-loop", "1", "-i", str(gradient_path)])
    command.extend(
        [
            "-filter_complex",
            (
                _youtube_filter(directory, payload, envelope)
                if youtube
                else _filter(payload, artist_file, title_file, cta_file, envelope)
            ),
            "-map",
            "[v]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "25",
            "-c:a",
            "aac",
            "-b:a",
            "384k" if youtube else "192k",
            "-movflags",
            "+faststart",
            "-progress",
            str(progress_file),
            "-t",
            f"{payload['duration']:.3f}",
            str(output),
        ]
    )
    if youtube:
        command[-1:-1] = [
            "-threads",
            "2",
            "-profile:v",
            "high",
            "-crf",
            "18",
            "-maxrate",
            "8M",
            "-bufsize",
            "16M",
            "-g",
            "12",
            "-flags",
            "+cgop",
            "-ar",
            "48000",
            "-ac",
            "2",
            *media_metadata.STRIP_OPTIONS,
        ]
    result = process.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        _on_tick=report,
    )
    if result.returncode or not output.is_file():
        raise PromoVideoError("Rendering video fallito. Riprova dalla sezione video.")
    _progress(factory, job_id, "Archiviazione video", 92)
    guard.check()

    output_media = None
    with factory() as session:
        try:
            g.vault_lock(session)
            job = session.scalar(
                select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
            )
            assert job is not None
            audio = session.get(TrackMedia, source_id)
            image = (
                session.get(TrackMedia, payload["image_id"])
                if payload.get("image_id")
                else None
            )
            background = (
                session.get(TrackMedia, payload["background_image_id"])
                if payload.get("background_image_id")
                else None
            )
            if (
                job.token != token
                or job.state != "running"
                or audio is None
                or (image is None and not image_optional)
                or not archive.available(audio)
                or (image is not None and not archive.available(image))
                or audio.sha256 != payload["audio_sha256"]
                or (image is not None and image.sha256 != payload["image_sha256"])
                or (
                    payload.get("background_image_id")
                    and (
                        background is None
                        or not archive.available(background)
                        or background.sha256 != payload["background_image_sha256"]
                    )
                )
            ):
                raise Interrupted()
            if youtube:
                _youtube_extras(session, track_id, payload)
            with output.open("rb") as stream:
                output_media = archive.store(
                    session,
                    track_id,
                    user_id,
                    "video",
                    stream,
                    (
                        Path(
                            mp3_export.safe_filename(
                                payload["artist"],
                                payload.get("track_title", payload["title"]),
                            )
                        ).stem
                        + "-youtube.mp4"
                    )
                    if youtube
                    else "promo-video.mp4",
                    source_media_id=source_id,
                    generated_youtube=youtube,
                )
            output_media.technical = {
                **output_media.technical,
                ("youtube_video" if youtube else "promo_video"): {
                    "image_id": image.id if image else None,
                    "background_image_id": background.id if background else None,
                    "start": payload["start"],
                    "duration": payload["duration"],
                    "visual_video": payload.get("visual_video", False),
                    "gradient": payload["gradient"],
                    "background_blur": payload.get("background_blur", 28),
                    "cta_text": payload["cta_text"],
                    "artist": payload["artist"],
                    "title": payload["title"],
                    **(
                        {
                            "color": payload["color"],
                            "show_title": payload["show_title"],
                            "canvas_only": canvas_only,
                            "sequence": payload.get("sequence"),
                            "canvas_id": payload.get("canvas_id"),
                            "final_image_id": payload.get("final_image_id"),
                        }
                        if youtube
                        else {}
                    ),
                },
            }
            job.output_media_id = output_media.id
            job.state, job.phase = (
                "succeeded",
                ("Video YouTube pronto" if youtube else "Minivideo pronto"),
            )
            job.payload = {**job.payload, "progress_percent": 100}
            session.add(
                AuditEvent(
                    kind="youtube.video_created" if youtube else "promo.video_created",
                    subject=f"media:{output_media.id}",
                    detail=f"job={job.id}",
                )
            )
            g.touch(session, track_id)
            session.commit()
        except Exception:
            if output_media:
                from app.services import vault

                vault.destroy(output_media.storage_path)
            raise
