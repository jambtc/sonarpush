"""SIP-0089: the cover reaches the lock screen and the car."""

from __future__ import annotations

import io
import wave

import pytest

from app.config import get_settings
from app.models import Track, TrackCollection, TrackCollectionItem
from app.services import track_archive as archive
from app.services import track_collections


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 4410)
    return out.getvalue()


def _track(session, user, title, cover=None):
    track = Track(title=title, catalog={"artist": "Duo"}, artwork_path=cover)
    session.add(track)
    session.flush()
    archive.store(session, track.id, user.id, "master", io.BytesIO(_wav()), "m.wav")
    session.commit()
    return track


def test_a_track_with_a_cover_carries_its_thumbnail(
    db_session, user, archive_env
):
    cover = archive_env / "cover.jpg"
    cover.write_bytes(b"jpg")
    track = _track(db_session, user, "Con copertina", str(cover))
    url = track_collections.track_payload(db_session, track)["artwork_url"]
    stamp = int(track.updated_at.timestamp())
    assert url == f"/api/tracks/{track.id}/artwork?thumbnail=1&v={stamp}"


def test_a_track_without_a_cover_has_none(db_session, user, archive_env):
    track = _track(db_session, user, "Senza copertina")
    assert track_collections.track_payload(db_session, track)["artwork_url"] is None


def test_the_track_list_hands_the_cover_to_the_player(
    logged_client, db_session, user, archive_env
):
    cover = archive_env / "cover.jpg"
    cover.write_bytes(b"jpg")
    track = _track(db_session, user, "In elenco", str(cover))
    page = logged_client.get("/").text
    button = page.split(f'data-play-title="{track.title}"', 1)[1].split(">", 1)[0]
    expected = f'data-play-artwork="/api/tracks/{track.id}/artwork?thumbnail=1&amp;v='
    assert expected in button


def test_the_playlist_page_hands_the_cover_to_the_player(
    logged_client, db_session, user, archive_env
):
    cover = archive_env / "cover.jpg"
    cover.write_bytes(b"jpg")
    track = _track(db_session, user, "In playlist", str(cover))
    collection = TrackCollection(title="Auto")
    db_session.add(collection)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=collection.id, track_id=track.id, position=1)
    )
    db_session.commit()
    page = logged_client.get("/raccolte").text
    assert f'data-play-artwork="/api/tracks/{track.id}/artwork?thumbnail=1&amp;v=' in page


def test_the_playlist_api_carries_the_cover(
    logged_client, db_session, user, archive_env
):
    track = _track(db_session, user, "Muta di copertina")
    collection = TrackCollection(title="Senza")
    db_session.add(collection)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=collection.id, track_id=track.id, position=1)
    )
    db_session.commit()
    rows = logged_client.get("/api/catalog/collections").json()
    row = next(item for item in rows if item["id"] == collection.id)
    assert "artwork_url" in row["tracks"][0]
    assert row["tracks"][0]["artwork_url"] is None
