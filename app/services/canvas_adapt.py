"""Local video-to-Canvas adaptation; original media is never replaced (SIP-0073)."""

from __future__ import annotations

import math
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, GenerationDelivery, GenerationJob, TrackMedia
from app.services import generation as g
from app.services import media_metadata, process, vault
from app.services import track_archive as archive
from app.services.promo_video import _progress, _reported_percent


class CanvasAdaptError(ValueError):
    pass


def enqueue(
    session: Session,
    media: TrackMedia,
    user_id: int,
    *,
    start: float = 0,
    duration: int = 6,
    mode: str = "crop",
    focal_x: float = 0.5,
    focal_y: float = 0.5,
) -> GenerationJob:
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role not in {"video", "canvas"} or not archive.available(media):
        raise CanvasAdaptError("Seleziona un video o Canvas disponibile.")
    total = float(media.technical.get("duration") or 0)
    if (
        not all(
            math.isfinite(value) for value in (start, duration, focal_x, focal_y, total)
        )
        or start < 0
        or not 3 <= duration <= 8
        or start + duration > total
        or mode not in {"crop", "contain"}
        or not 0 <= focal_x <= 1
        or not 0 <= focal_y <= 1
    ):
        raise CanvasAdaptError(
            "Scegli un estratto disponibile di 3–8 secondi e un ritaglio valido."
        )
    recipe = {
        "start": start,
        "duration": duration,
        "mode": mode,
        "focal_x": focal_x,
        "focal_y": focal_y,
        "renderer": "canvas-adapt-v1",
    }
    request_key = g.digest(["canvas_adapt", media.id, media.sha256, recipe])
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
        kind="canvas_adapt",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            "request_key": request_key,
            "source_sha256": media.sha256,
            "uploader_id": user_id,
            "recipe": recipe,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="canvas.adapt_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def execute(factory, job_id: int, token: str, guard, directory: Path) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        source = session.get(TrackMedia, job.source_media_id)
        if (
            source is None
            or source.role not in {"video", "canvas"}
            or not archive.available(source)
            or source.sha256 != job.payload["source_sha256"]
        ):
            raise Interrupted()
        source_path = archive.media_path(source)
        track_id, user_id = source.track_id, job.payload["uploader_id"]
        recipe = job.payload["recipe"]
        filename = f"{Path(source.original_filename).stem}-canvas.mp4"
    if recipe["mode"] == "crop":
        fit = (
            "scale=576:1024:force_original_aspect_ratio=increase,"
            f"crop=576:1024:(iw-ow)*{recipe['focal_x']}:(ih-oh)*{recipe['focal_y']}"
        )
    else:
        fit = (
            "scale=576:1024:force_original_aspect_ratio=decrease,"
            "pad=576:1024:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    output, progress = directory / "canvas.mp4", directory / "canvas-progress.txt"
    _progress(factory, job_id, "Adattamento Canvas", 25)
    last = -1

    def report(_: float) -> None:
        nonlocal last
        percent = _reported_percent(progress, recipe["duration"])
        if percent is not None and percent != last:
            _progress(factory, job_id, "Adattamento Canvas", percent)
            last = percent

    result = process.run(
        [
            "ffmpeg",
            "-protocol_whitelist",
            "file,pipe",
            "-y",
            "-hide_banner",
            "-nostats",
            "-ss",
            str(recipe["start"]),
            "-i",
            str(source_path),
            "-t",
            str(recipe["duration"]),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            fit
            + ",setsar=1,setpts=PTS-STARTPTS,fps=25,"
            + f"tpad=stop_mode=clone:stop_duration={recipe['duration']},"
            + "format=yuv420p",
            "-frames:v",
            str(recipe["duration"] * 25),
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-movflags",
            "+faststart",
            *media_metadata.STRIP_OPTIONS,
            "-progress",
            str(progress),
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
        _on_tick=report,
    )
    if result.returncode or not output.is_file():
        raise CanvasAdaptError("Adattamento Canvas fallito. Verifica il video e riprova.")
    guard.check()
    _progress(factory, job_id, "Archiviazione Canvas", 92)
    stored = None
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
                or source.role not in {"video", "canvas"}
                or not archive.available(source)
                or source.sha256 != job.payload["source_sha256"]
            ):
                raise Interrupted()
            with output.open("rb") as stream:
                stored = archive.store(
                    session,
                    track_id,
                    user_id,
                    "canvas",
                    stream,
                    filename,
                    source_media_id=source.id,
                )
            stored.technical = {**stored.technical, "canvas_recipe": recipe}
            job.output_media_id = stored.id
            job.state, job.phase = "succeeded", "Canvas adattato pronto"
            job.payload = {**job.payload, "progress_percent": 100}
            session.add(
                AuditEvent(
                    kind="canvas.adapted",
                    subject=f"media:{stored.id}",
                    detail=f"job={job.id}",
                )
            )
            g.touch(session, track_id)
            session.commit()
        except Exception:
            if stored:
                vault.destroy(stored.storage_path)
            raise
