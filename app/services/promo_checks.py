"""What a post needs before publishing it by hand (SIP-0103).

sonarpush does not publish: the author copies the text and downloads the
files. This checklist says what is ready for that, from data the page already
has, and points to where each missing piece is made.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.services import generation as g

EXPIRING_SOON = timedelta(hours=3)


def _row(key, name, requirement, state, target, action, icon, note="", when=""):
    return {
        "key": key,
        "name": name,
        "requirement": requirement,
        "state": state,
        "target": target,
        "action": action,
        "icon": icon,
        "note": note,
        "when": when,
    }


def _videos(media: list[dict]) -> dict:
    generated = [
        m
        for m in media
        if m["available"]
        and (m.get("video_kind") or {}).get("kind") in ("promo", "youtube")
        and (m.get("video_kind") or {}).get("expires_at")
    ]
    if not generated:
        return _row(
            "video",
            "Generated video",
            "Optional: generated videos stay available for 24 hours",
            "optional",
            "video-promotion",
            "Open Video",
            "video",
        )
    last = max(datetime.fromisoformat(m["video_kind"]["expires_at"]) for m in generated)
    state = "check" if last - g.now() < EXPIRING_SOON else "ready"
    return _row(
        "video",
        "Generated video",
        "Optional: generated videos stay available for 24 hours",
        state,
        "video-promotion",
        "Open Video",
        "video",
        note="expiring" if state == "check" else "",
        when=last.isoformat(),
    )


def rows(kit: dict, media: list[dict], image_rows: list[dict]) -> list[dict]:
    canvas = next((row for row in image_rows if row["key"] == "canvas"), None)
    canvas_state = (canvas or {}).get("state", "missing")
    return [
        _row(
            "text",
            "Post text",
            "Written or generated, then saved",
            "ready" if kit.get("has_text") and kit.get("text") else "missing",
            "promotion-text",
            "Write the post",
            "pen",
        ),
        _row(
            "link",
            "Public link",
            "Where people listen: a smart link or the Spotify page",
            "ready" if kit.get("link") else "missing",
            "identificativi",
            "Add a public link",
            "link",
        ),
        _row(
            "media",
            "Post media",
            "At least one image or video to attach",
            "ready" if kit.get("media") else "missing",
            "photo-upload-form",
            "Add an image",
            "image",
        ),
        _videos(media),
        _row(
            "canvas",
            "Spotify Canvas",
            "Ready, or skipped with a reason",
            "ready" if canvas_state in ("ready", "skipped") else canvas_state,
            "video-files",
            "Open the Canvas",
            "video",
        ),
    ]
