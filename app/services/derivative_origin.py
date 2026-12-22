"""Which master a material was made from (SIP-0098).

Stems, MIDI, the MP3 and keyboard copies and the generated videos all keep
the master they came from in `source_media_id`. The track page shows it next
to each material and warns when that master is no longer the active one.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings


def masters(media: list[dict]) -> dict[int, dict]:
    """Every master of the track by id, with whether it is the active one."""
    return {
        row["id"]: {
            "filename": row["filename"],
            "version": row["version"],
            "active": bool(row["selected_master"]),
        }
        for row in media
        if row["role"] == "master"
    }


def local_time(value: str | datetime | None) -> str:
    """A stored UTC time as day and minute in the app's time zone."""
    if not value:
        return ""
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except ValueError:
        return ""
    try:
        zone = ZoneInfo(get_settings().tz)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    return moment.astimezone(zone).strftime("%d/%m/%Y %H:%M")
