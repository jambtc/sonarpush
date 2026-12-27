"""The delivery checklist of a release (SIP-0102).

The delivery snapshot already decides whether a package can be made; it lists
what is missing as technical lines. Here the same items are grouped by where
they are fixed, with plain words and the tab that fixes them. Nothing is
added to the rule: a group is ready exactly when the snapshot has nothing
missing for it.
"""

from __future__ import annotations

# key, name, requirement, target tab or section, action, icon. English source
# keys: the template translates them.
GROUPS = (
    (
        "master",
        "Audio master",
        "An active master for each track, under 1 GB",
        "file",
        "Open Audio",
        "music",
    ),
    (
        "cover",
        "Release cover",
        "Square JPG or PNG, at least 1000 px, from a track of the release",
        "copertina",
        "Open the cover",
        "cover",
    ),
    (
        "credits",
        "Credits and rights",
        (
            "Songwriter or composer and rights confirmed; "
            "performer and producer for Apple Music"
        ),
        "diritti",
        "Open Rights",
        "pen",
    ),
    (
        "track",
        "Track details",
        "Artist, language and the declarations the stores ask for",
        "dati",
        "Open Details",
        "list",
    ),
    (
        "release",
        "Release details",
        "Artist, language, genre, stores and territories",
        "release-data",
        "Open release details",
        "package",
    ),
)

# The snapshot's item keys, in words.
ITEMS = {
    "artist": "artist",
    "language": "language",
    "genre": "genre",
    "stores": "stores",
    "territories": "territories",
    "tracks": "at least one track",
    "single_track": "exactly one track for a single",
    "cover": "a suitable cover",
    "rights_confirmed": "rights confirmation",
    "explicit": "explicit content",
    "instrumental": "instrumental",
    "has_featured": "featured artists",
    "previously_released": "previously released",
    "artist_profile_existing": "existing artist profile",
    "composition_type": "original or cover",
    "cover_original_artist": "original artist of the cover",
    "cover_original_title": "original title of the cover",
    "cover_license_confirmed": "cover licence",
    "featured": "featured artist",
    "original_release_date": "original release date",
    "spotify_artist_url": "Spotify artist profile",
    "apple_artist_url": "Apple Music artist profile",
    "songwriter": "songwriter or composer",
    "performer": "performer credit",
    "producer": "producer credit",
    "master": "master audio",
    "master_size": "master under 1 GB",
    "duration": "total length under 10 hours",
    "average_duration": "tracks of at least 60 seconds on average",
}


def _master_check(master_validation: dict) -> dict:
    """The technical state of the active master (SIP-0104 phase 7).

    Advice only: the package does not wait for it, the author decides.
    """
    state = master_validation["state"]
    if state in ("ready", "notes") and not master_validation.get("validated", True):
        state = "fix"
    return {
        "key": "master_check",
        "name": "Technical check of the master",
        "requirement": "Measured on the active master; it does not block the package",
        "target": "audio-file",
        "action": "Open the analysis",
        "icon": "music",
        "state": {"ready": "ready", "notes": "ready", "fix": "check"}.get(state, "unfit"),
        "verdict": master_validation["label"],
        "missing": [],
    }


def rows(
    validation: dict, checks: list[dict], master_validation: dict | None = None
) -> list[dict]:
    several = len(validation.get("tracks") or []) > 1
    out = []
    for key, name, requirement, target, action, icon in GROUPS:
        items = [
            {
                "item": ITEMS.get(check["item"], check["item"]),
                "title": check["title"] if several else "",
            }
            for check in checks
            if check["group"] == key
        ]
        out.append(
            {
                "key": key,
                "name": name,
                "requirement": requirement,
                "target": target,
                "action": action,
                "icon": icon,
                "state": "missing" if items else "ready",
                "missing": items,
            }
        )
    if master_validation:
        out.insert(1, _master_check(master_validation))
    out.append(_codes(validation))
    canvas = _canvas(validation)
    if canvas:
        out.append(canvas)
    return out


def _codes(validation: dict) -> dict:
    """ISRC and UPC: the distributor can assign them, so they never block."""
    release_ids = (validation.get("release") or {}).get("identifiers") or {}
    tracks = validation.get("tracks") or []
    has_upc = bool(release_ids.get("upc"))
    has_isrc = bool(tracks) and all(
        (t.get("identifiers") or {}).get("isrc") for t in tracks
    )
    return {
        "key": "codes",
        "name": "ISRC and UPC codes",
        "requirement": "If you already have them; otherwise the distributor assigns them",
        "target": "identificativi",
        "action": "Open Codes",
        "icon": "link",
        "state": "ready" if has_upc and has_isrc else "optional",
        "missing": [],
        "has_upc": has_upc,
        "has_isrc": has_isrc,
    }


def _canvas(validation: dict) -> dict | None:
    """The Canvas only matters for Spotify, and does not block the package."""
    stores = {
        s.lower()
        for s in (validation.get("release") or {}).get("data", {}).get("stores", [])
    }
    if "spotify" not in stores:
        return None
    missing = bool(validation.get("missing_materials"))
    return {
        "key": "canvas",
        "name": "Spotify Canvas",
        "requirement": (
            "A Canvas, or the reason to deliver without it; it does not block the package"
        ),
        "target": "video-files",
        "action": "Open the Canvas",
        "icon": "video",
        "state": "check" if missing else "ready",
        "missing": [],
    }
