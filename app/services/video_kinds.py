"""What a video file is, said the same way everywhere (SIP-0099).

Three products overlap on the track page: the vertical promotional video,
the landscape YouTube video and the muted Spotify Canvas. Each gets one name,
used in the Video tab, in Promotion and in screen reader labels, and one line
with its format, real size, duration and, for generated videos, the moment
the file goes away.
"""

from __future__ import annotations

from app.models import TrackMedia
from app.services import track_archive as archive

# English source keys: the template translates them.
NAMES = {
    "promo": "Promotional video",
    "youtube": "YouTube video",
    "canvas": "Spotify Canvas",
    "video": "Uploaded video",
}


def kind_of(role: str, technical: dict | None) -> str | None:
    technical = technical or {}
    if role == "canvas":
        return "canvas"
    if role != "video":
        return None
    if technical.get("promo_video"):
        return "promo"
    if technical.get("youtube_video"):
        return "youtube"
    return "video"


def duration_label(seconds: float | None) -> str:
    """Short clips in seconds, a whole track as minutes and seconds."""
    if not seconds or seconds <= 0:
        return ""
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s"
    return f"{whole // 60}:{whole % 60:02d}"


def describe(media: TrackMedia) -> dict | None:
    kind = kind_of(media.role, media.technical)
    if kind is None:
        return None
    technical = media.technical or {}
    recipe = technical.get("promo_video") or technical.get("youtube_video") or {}
    if not isinstance(recipe, dict):
        recipe = {}
    width = technical.get("width") or recipe.get("width")
    height = technical.get("height") or recipe.get("height")
    duration = technical.get("duration") or recipe.get("duration")
    expires = archive.generated_video_expires_at(media)
    return {
        "kind": kind,
        "name": NAMES[kind],
        "size": f"{width} × {height}" if width and height else "",
        "duration": duration_label(float(duration) if duration else None),
        "muted": kind == "canvas",
        "expires_at": expires.isoformat() if expires else None,
    }
