"""Lock-screen previous and next on a track page follow the track list."""

from __future__ import annotations

import html
import io
import json
import re
import wave
from datetime import UTC, datetime

import pytest

from app.config import get_settings
from app.models import Release, ReleaseTrack, Track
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


def _track(session, user, title, *, date=None, audio=True, closed=False):
    track = Track(
        title=title,
        catalog={"artist": "Duo"},
        closed_at=datetime.now(UTC) if closed else None,
    )
    session.add(track)
    session.flush()
    if date:
        release = Release(title=title, kind="single", data={"planned_date": date})
        session.add(release)
        session.flush()
        session.add(ReleaseTrack(release_id=release.id, track_id=track.id, position=1))
    if audio:
        archive.store(session, track.id, user.id, "master", io.BytesIO(_wav()), "m.wav")
    session.commit()
    return track


def test_the_queue_follows_the_default_list_order(db_session, user, archive_env):
    old = _track(db_session, user, "Vecchio", date="2025-01-01")
    new = _track(db_session, user, "Nuovo", date="2026-06-01")
    undated = _track(db_session, user, "Senza data")
    closed = _track(db_session, user, "Concluso", date="2026-01-01", closed=True)
    # Open tracks by release date, newest first; no date goes on top.
    assert [t.id for t in tl.queue_around(db_session, new)] == [
        undated.id,
        new.id,
        old.id,
    ]
    # A closed track walks the whole catalogue.
    assert closed.id in [t.id for t in tl.queue_around(db_session, closed)]


def test_the_queue_stops_at_its_reach(db_session, user, archive_env, monkeypatch):
    monkeypatch.setattr(tl, "QUEUE_REACH", 1)
    tracks = [
        _track(db_session, user, f"T{i}", date=f"2026-0{i}-01", audio=False)
        for i in range(1, 6)
    ]
    middle = tracks[2]
    around = [t.title for t in tl.queue_around(db_session, middle)]
    assert around == ["T4", "T3", "T2"]


def test_the_track_page_carries_the_playable_neighbours(
    logged_client, db_session, user, archive_env
):
    first = _track(db_session, user, "Primo", date="2026-03-01")
    silent = _track(db_session, user, "Muto", date="2026-02-01", audio=False)
    last = _track(db_session, user, "Ultimo", date="2026-01-01")
    page = logged_client.get(f"/brani/{last.id}").text
    found = re.search(r"data-listen-queue='([^']*)'", page)
    assert found
    assert "data-audio-controls" in page
    assert 'data-play="Ascolta"' in page
    assert 'data-duration="' in page
    queue = json.loads(html.unescape(found.group(1)))
    # Tracks without audio are skipped: next and previous always play.
    assert [item["id"] for item in queue] == [first.id, last.id]
    assert silent.id not in [item["id"] for item in queue]
    assert all(item["audio_url"] for item in queue)
