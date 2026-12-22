"""SIP-0094: save a track on the phone for listening without network."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import Track, TrackCollection, TrackCollectionItem, TrackMedia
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


def _track(session, user, title):
    track = Track(title=title, catalog={"artist": "Duo"})
    session.add(track)
    session.flush()
    archive.store(session, track.id, user.id, "master", io.BytesIO(_wav()), "m.wav")
    session.commit()
    return track


def _master(session, track):
    return session.query(TrackMedia).filter_by(track_id=track.id, role="master").one()


def test_a_wav_master_is_saved_as_lossless_flac(db_session, user, archive_env):
    track = _track(db_session, user, "Senza perdita")
    master = _master(db_session, track)
    payload = track_collections.track_payload(db_session, track)
    assert payload["offline_url"] == f"/api/catalog/media/{master.id}/lossless"
    # Streaming from the list stays on the light copy.
    assert "/lossless" not in payload["audio_url"]


@pytest.mark.parametrize("content_type", ["audio/mpeg", "audio/flac"])
def test_flac_and_mp3_masters_are_saved_as_they_are(monkeypatch, content_type):
    monkeypatch.setattr(archive, "available", lambda media: True)
    master = TrackMedia(id=9, role="master", content_type=content_type)
    assert track_collections.offline_url(master) == "/api/catalog/media/9/preview"


def test_the_lossless_copy_is_flac_and_leaves_nothing_on_the_server(
    logged_client, db_session, user, archive_env
):
    import tempfile

    track = _track(db_session, user, "Da giudicare")
    master = _master(db_session, track)
    temp = Path(tempfile.gettempdir())
    before = set(temp.glob("sonarpush-lossless-*"))
    response = logged_client.get(f"/api/catalog/media/{master.id}/lossless")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "audio/flac"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.content[:4] == b"fLaC"
    assert set(temp.glob("sonarpush-lossless-*")) == before


def test_the_lossless_copy_keeps_the_bit_depth(db_session, user, archive_env):
    import subprocess

    from app.services import audio_preview

    track = _track(db_session, user, "Profondita")
    path = audio_preview.lossless_copy(_master(db_session, track))
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels,bits_per_raw_sample",
                "-of",
                "default=nw=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    finally:
        path.unlink(missing_ok=True)
    assert "sample_rate=44100" in probe
    assert "channels=2" in probe
    assert "bits_per_raw_sample=16" in probe


def test_the_lossless_copy_needs_a_login_and_a_master(
    client, logged_client, db_session, user, archive_env
):
    track = _track(db_session, user, "Protetto")
    master = _master(db_session, track)
    url = f"/api/catalog/media/{master.id}/lossless"
    master.role = "stem"
    db_session.commit()
    assert logged_client.get(url).status_code == 409
    logged_client.cookies.clear()
    assert client.get(url, follow_redirects=False).status_code in (302, 303, 401)


def test_nothing_to_save_without_a_usable_master(monkeypatch):
    assert track_collections.offline_url(None) is None
    monkeypatch.setattr(archive, "available", lambda media: False)
    master = TrackMedia(id=9, role="master", content_type="audio/wav")
    assert track_collections.offline_url(master) is None


def test_the_track_list_offers_the_arrow(logged_client, db_session, user, archive_env):
    track = _track(db_session, user, "In elenco")
    master = _master(db_session, track)
    page = logged_client.get("/").text
    button = page.split(f'data-track-id="{track.id}"', 1)[1].split(">", 1)[0]
    assert f'data-offline-url="/api/catalog/media/{master.id}/lossless"' in button
    assert 'data-offline-title="In elenco"' in button
    assert "data-offline-labels" in page
    assert "Salva sul telefono: In elenco" in page


def test_a_track_without_master_has_no_arrow(logged_client, db_session):
    db_session.add(Track(title="Muto", catalog={}))
    db_session.commit()
    page = logged_client.get("/").text
    assert "data-offline-save" not in page
    assert "offline-save-empty" in page


def test_the_playlist_offers_the_arrow(logged_client, db_session, user, archive_env):
    track = _track(db_session, user, "In playlist")
    collection = TrackCollection(title="Viaggio")
    db_session.add(collection)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=collection.id, track_id=track.id, position=1)
    )
    db_session.commit()
    page = logged_client.get("/raccolte").text
    body = page.split(f'id="collection-{collection.id}"', 1)[1]
    assert 'data-offline-save data-offline-state="idle"' in body
    assert "data-offline-labels" in page


def test_the_title_is_escaped_in_the_button(logged_client, db_session, user, archive_env):
    _track(db_session, user, '<b onclick="x()">Notte</b>')
    page = logged_client.get("/").text
    assert 'data-offline-title="&lt;b onclick=' in page
    assert '<b onclick="x()">' not in page


def test_the_service_worker_keeps_saved_tracks_across_releases():
    script = Path("app/static/sw.js").read_text()
    assert "const OFFLINE_CACHE = 'sonarpush-offline-v1';" in script
    assert "key !== VERSION && key !== OFFLINE_CACHE" in script
    assert "/^\\/__offline__\\/audio\\/(\\d+)$/" in script
    module = Path("frontend/offline.js").read_text()
    assert "export const OFFLINE_CACHE = 'sonarpush-offline-v1'" in module
