"""Deleting a whole track from its page, and the empty notice of Downloads."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import (
    AuditEvent,
    Campaign,
    GenerationJob,
    Release,
    ReleaseTrack,
    Track,
    TrackMedia,
)
from app.services import track_archive as archive
from tests.test_tracklist import headers, link_release, make_track

ROOT = Path(__file__).resolve().parents[1]


def _delete(client, track, body=None, **kwargs):
    payload = {
        "expected_updated_at": track.updated_at.isoformat(),
        "confirmation": "ELIMINA",
    }
    payload.update(body or {})
    return client.request("DELETE", f"/api/tracks/{track.id}", json=payload, **kwargs)


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


@pytest.fixture
def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x00\x00" * 44100 * 4)
    return out.getvalue()


@pytest.fixture
def stored(db_session, user, archive_env, wav_bytes):
    track = make_track(db_session, "Prova da eliminare")
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()
    db_session.refresh(track)
    return track, media, archive.media_path(media)


def test_open_track_deleted_with_typed_consent(logged_client, db_session, stored):
    track, media, path = stored
    track_id, media_id = track.id, media.id
    assert track.closed_at is None and path.is_file()
    response = _delete(logged_client, track, headers=headers(logged_client))
    assert response.status_code == 200, response.text
    assert not path.exists()
    db_session.expire_all()
    assert db_session.get(Track, track_id) is None
    assert db_session.get(TrackMedia, media_id) is None
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.kind == "track.deleted")
    )
    assert event.subject == f"track:{track_id}"
    assert "Prova da eliminare" in event.detail


@pytest.mark.parametrize("confirmation", [None, "", "elimina", "ELIMINA "])
def test_open_track_not_deleted_without_exact_consent(
    logged_client, db_session, stored, confirmation
):
    track, media, path = stored
    response = _delete(
        logged_client,
        track,
        {"confirmation": confirmation},
        headers=headers(logged_client),
    )
    assert response.status_code == 409
    assert path.is_file()
    assert db_session.get(Track, track.id) is not None


def test_delete_requires_csrf(logged_client, db_session, stored):
    track, _, path = stored
    response = _delete(logged_client, track)
    assert response.status_code == 400
    assert path.is_file() and db_session.get(Track, track.id) is not None


def test_delete_requires_login(client, logged_client, db_session, stored):
    track, _, path = stored
    token = headers(logged_client)
    logged_client.post("/logout", headers=token)
    response = _delete(client, track, headers=token)
    # The CSRF check runs first on this route: the token of the closed session
    # is refused (403) before the missing login (401). Either way, nothing goes.
    assert response.status_code in (401, 403)
    assert path.is_file() and db_session.get(Track, track.id) is not None


def test_delete_leaves_other_track_untouched(
    logged_client, db_session, user, stored, wav_bytes
):
    track, _, _ = stored
    other = make_track(db_session, "Altro brano")
    other_media = archive.store(
        db_session, other.id, user.id, "master", io.BytesIO(wav_bytes), "o.wav"
    )
    db_session.commit()
    other_path = archive.media_path(other_media)
    db_session.refresh(track)
    assert (
        _delete(logged_client, track, headers=headers(logged_client)).status_code == 200
    )
    db_session.expire_all()
    assert db_session.get(Track, other.id) is not None
    assert db_session.get(TrackMedia, other_media.id) is not None
    assert other_path.is_file()


def test_active_job_blocks_deletion(logged_client, db_session, stored):
    track, _, path = stored
    campaign = Campaign(track_id=track.id, name="c")
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        GenerationJob(
            campaign_id=campaign.id,
            kind="canvas",
            key="del-1",
            payload={},
            state="running",
        )
    )
    db_session.commit()
    db_session.refresh(track)
    response = _delete(logged_client, track, headers=headers(logged_client))
    assert response.status_code == 409
    assert "attive" in response.json()["detail"]
    assert path.is_file() and db_session.get(Track, track.id) is not None


def test_shared_release_only_detaches_track(logged_client, db_session, archive_env):
    first = make_track(db_session, "Uno")
    second = make_track(db_session, "Due")
    release = link_release(db_session, first, state="draft")
    db_session.add(ReleaseTrack(release_id=release.id, track_id=second.id, position=2))
    db_session.commit()
    db_session.refresh(first)
    response = _delete(logged_client, first, headers=headers(logged_client))
    assert response.status_code == 200, response.text
    db_session.expire_all()
    assert db_session.get(Track, first.id) is None
    assert db_session.get(Track, second.id) is not None
    assert db_session.get(Release, release.id) is not None
    links = db_session.scalars(
        select(ReleaseTrack).where(ReleaseTrack.release_id == release.id)
    ).all()
    assert [link.track_id for link in links] == [second.id]


def test_track_page_has_delete_control_after_audio_delete(logged_client, stored):
    track, _, _ = stored
    html = logged_client.get(f"/brani/{track.id}").text
    assert html.count('id="delete-track"') == 1
    assert html.index('id="audio-delete"') < html.index('id="track-delete"')
    panel = html.split('id="track-delete"')[1].split("</details>")[0]
    assert "ELIMINA" in panel and "Elimina brano" in panel


def test_empty_notice_is_hidden_by_css_when_hidden_attribute_is_set():
    """display:grid on .empty-stage used to win over [hidden] (Downloads page)."""
    css = (ROOT / "frontend" / "styles" / "app.css").read_text()
    assert ".empty-stage[hidden] { display: none; }" in css
