"""SIP-0096: fixes from the phone test after the listening work."""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import (
    Release,
    ReleaseTrack,
    Track,
    TrackCollection,
    TrackCollectionItem,
    TrackMedia,
)
from app.services import audio_preview
from app.services import track_archive as archive
from app.services import tracklist as tl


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


def test_ready_counts_only_open_tracks_like_its_filter(db_session):
    open_track = Track(title="Aperto", catalog={})
    closed_track = Track(title="Concluso", catalog={}, closed_at=datetime.now(UTC))
    release = Release(title="Pronta", kind="album", data={}, state="ready")
    db_session.add_all([open_track, closed_track, release])
    db_session.flush()
    db_session.add_all(
        [
            ReleaseTrack(release_id=release.id, track_id=open_track.id, position=1),
            ReleaseTrack(release_id=release.id, track_id=closed_track.id, position=2),
        ]
    )
    db_session.commit()
    summary = tl.summary(db_session)
    assert summary["open"] == 1
    assert summary["ready"] == 1


def test_the_track_page_streams_the_light_copy_not_the_master(
    logged_client, db_session, user, archive_env
):
    track = _track(db_session, user, "Scheda")
    master = (
        db_session.query(TrackMedia).filter_by(track_id=track.id, role="master").one()
    )
    copy = audio_preview.listening_path(master)
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"mp3")
    page = logged_client.get(f"/brani/{track.id}").text
    hero = page.split('class="track-hero"', 1)[1].split("</section>", 1)[0]
    assert f'src="/api/catalog/media/{master.id}/listen"' in hero
    assert f'data-offline-url="/api/catalog/media/{master.id}/lossless"' in hero
    assert f'data-track-id="{track.id}"' in hero
    assert f"/api/catalog/media/{master.id}/preview" not in hero


def test_playlist_rows_show_the_cover(logged_client, db_session, user, archive_env):
    cover = archive_env / "cover.jpg"
    cover.write_bytes(b"jpg")
    track = _track(db_session, user, "Con copertina", str(cover))
    bare = _track(db_session, user, "Senza copertina")
    collection = TrackCollection(title="Viaggio")
    db_session.add(collection)
    db_session.flush()
    db_session.add_all(
        [
            TrackCollectionItem(
                collection_id=collection.id, track_id=track.id, position=1
            ),
            TrackCollectionItem(
                collection_id=collection.id, track_id=bare.id, position=2
            ),
        ]
    )
    db_session.commit()
    body = logged_client.get("/raccolte").text.split(
        f'id="collection-{collection.id}"', 1
    )[1]
    assert f'<img src="/api/tracks/{track.id}/artwork?thumbnail=1&amp;v=' in body
    assert body.count('class="row-cover queue-cover"') == 2
    assert 'class="cover-empty"' in body


def test_deposit_bodies_keep_their_name(logged_client):
    page = logged_client.get("/anagrafiche/enti").text
    assert "<h1>Enti di deposito</h1>" in page
    assert "Enti di collecting" not in page


def test_head_button_icons_have_a_size():
    css = Path("frontend/styles/app.css").read_text()
    assert ".catalog-head .button svg { width: 18px; height: 18px;" in css


def test_offline_navigation_opens_the_saved_tracks():
    script = Path("app/static/sw.js").read_text()
    assert (
        "event.respondWith(fetch(request).catch(async () => "
        "(await caches.match(SAVED_PAGE)) || offlinePage()));"
    ) in script
