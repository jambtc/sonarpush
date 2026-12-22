"""What each channel needs from the track's images, and whether it has it
(SIP-0101).

The cover, the Spotify Canvas and the pictures used by videos and posts live
in different places of the track page. This module puts their requirements
and their state side by side, using the checks that already decide delivery:
it adds no rule of its own.
"""

from __future__ import annotations

from app.services import video_kinds

COVER_RECOMMENDED_PX = 3000


def _fmt(media: dict) -> str:
    kind = (media.get("content_type") or "").split("/")[-1].upper()
    return "JPG" if kind == "JPEG" else kind


def _size(media: dict) -> str:
    technical = media.get("technical") or {}
    width, height = technical.get("width"), technical.get("height")
    return f"{width} × {height} px" if width and height else ""


def _cover(media: list[dict]) -> dict:
    row = {
        "key": "cover",
        "name": "Distributor cover",
        "requirement": "Square JPG or PNG, RGB, at least 1000 px (3000 recommended)",
        "target": "copertina",
        "action": "Open the cover",
        "thumb_id": None,
        "detail": "",
        "note": "",
    }
    chosen = next(
        (
            m
            for m in media
            if m["role"] == "cover" and m["available"] and m["selected_cover"]
        ),
        None,
    )
    if chosen is None:
        return {**row, "state": "missing"}
    row["thumb_id"] = chosen["id"]
    row["detail"] = " · ".join(part for part in (_fmt(chosen), _size(chosen)) if part)
    if not chosen.get("cover_delivery_ok"):
        return {
            **row,
            "state": "unfit",
            "note": " ".join(chosen.get("cover_issues") or []),
        }
    width = (chosen.get("technical") or {}).get("width") or 0
    if width < COVER_RECOMMENDED_PX:
        row["note"] = "below_recommended"
    return {**row, "state": "ready"}


def _canvas(media: list[dict], skip_reason: str) -> dict:
    row = {
        "key": "canvas",
        "name": "Spotify Canvas",
        "requirement": "Vertical 9:16 MP4, 3–8 seconds, 720–1080 px high, no audio",
        "target": "video-files",
        "action": "Open the Canvas",
        "thumb_id": None,
        "detail": "",
        "note": "",
    }
    canvases = [m for m in media if m["role"] == "canvas" and m["available"]]
    if canvases:
        canvas = canvases[0]
        spec = canvas.get("video_kind") or {}
        row["thumb_id"] = canvas["id"]
        row["detail"] = " · ".join(
            part for part in ("MP4", spec.get("size"), spec.get("duration")) if part
        )
        warning = (canvas.get("technical") or {}).get("canvas_warning")
        if warning:
            return {**row, "state": "check", "note": warning}
        return {**row, "state": "ready"}
    if skip_reason:
        return {**row, "state": "skipped", "note": skip_reason}
    return {**row, "state": "missing"}


def _visuals(media: list[dict]) -> dict:
    usable = [
        m
        for m in media
        if m["available"]
        and m["role"] in ("photo", "cover", "video", "canvas")
        # A photo still waiting for review is not usable yet.
        and (m.get("technical") or {}).get("ai_review_status") != "pending"
        and video_kinds.kind_of(m["role"], m.get("technical")) not in ("promo", "youtube")
    ]
    row = {
        "key": "visuals",
        "name": "Pictures for videos and posts",
        "requirement": (
            "At least one image or clip for the promotional video, "
            "the YouTube video and the post"
        ),
        "target": "photo-upload-form",
        "action": "Add an image",
        "thumb_id": next(
            (m["id"] for m in usable if m["role"] in ("photo", "cover")), None
        ),
        "detail": "",
        "note": "",
        "count": len(usable),
    }
    return {**row, "state": "ready" if usable else "missing"}


def rows(media: list[dict], canvas_skip_reason: str = "") -> list[dict]:
    return [_cover(media), _canvas(media, canvas_skip_reason or ""), _visuals(media)]
