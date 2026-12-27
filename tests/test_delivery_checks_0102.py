"""SIP-0102: the delivery checklist groups what the package still needs."""

from __future__ import annotations

from app.services import delivery_checks


def _validation(tracks=1, stores=("Spotify",), materials=(), upc="", isrc=""):
    return {
        "release": {
            "data": {"stores": list(stores)},
            "identifiers": {"upc": upc} if upc else {},
        },
        "tracks": [
            {"title": f"Brano {n}", "identifiers": {"isrc": isrc} if isrc else {}}
            for n in range(tracks)
        ],
        "missing_materials": list(materials),
    }


def _by_key(rows):
    return {row["key"]: row for row in rows}


def test_each_group_is_ready_only_without_missing_items():
    rows = _by_key(
        delivery_checks.rows(
            _validation(),
            [
                {"group": "credits", "item": "songwriter", "title": "Brano 0"},
                {"group": "release", "item": "genre", "title": ""},
            ],
        )
    )
    assert rows["credits"]["state"] == "missing"
    assert rows["credits"]["missing"] == [{"item": "songwriter or composer", "title": ""}]
    assert rows["release"]["missing"][0]["item"] == "genre"
    assert rows["master"]["state"] == rows["cover"]["state"] == "ready"


def test_the_track_title_is_named_only_when_the_release_has_several():
    check = [{"group": "track", "item": "language", "title": "Brano 1"}]
    single = _by_key(delivery_checks.rows(_validation(tracks=1), check))
    album = _by_key(delivery_checks.rows(_validation(tracks=2), check))
    assert single["track"]["missing"][0]["title"] == ""
    assert album["track"]["missing"][0]["title"] == "Brano 1"


def test_codes_never_block_and_canvas_only_matters_for_spotify():
    rows = _by_key(delivery_checks.rows(_validation(materials=["x"]), []))
    assert rows["codes"]["state"] == "optional"
    assert rows["canvas"]["state"] == "check"
    assert "UPC" not in rows["codes"]["name"]
    assert (
        _by_key(delivery_checks.rows(_validation(upc="123"), []))["codes"]["state"]
        == "optional"
    )
    full = _by_key(delivery_checks.rows(_validation(isrc="IT1"), []))
    assert full["codes"]["state"] == "ready" and full["canvas"]["state"] == "ready"
    assert "canvas" not in _by_key(
        delivery_checks.rows(_validation(stores=("Deezer",)), [])
    )


def test_every_snapshot_item_has_words():
    """An item the snapshot can name must not reach the page as a raw key."""
    import re
    from pathlib import Path

    source = Path("app/services/distribution.py").read_text()
    keys = set(
        re.findall(
            r'need\(\s*"[a-z]+",\s*(?:f?"[^"]*"|translate_format\([^)]*\)[^,]*),\s*"([a-z_]+)"',
            source,
            re.S,
        )
    )
    keys |= {
        "artist",
        "language",
        "genre",
        "stores",
        "territories",
        "rights_confirmed",
        "explicit",
        "instrumental",
        "has_featured",
        "previously_released",
        "artist_profile_existing",
        "cover_original_artist",
        "cover_original_title",
        "performer",
        "producer",
    }
    assert keys <= set(delivery_checks.ITEMS), keys - set(delivery_checks.ITEMS)
