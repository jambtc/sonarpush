"""SIP-0056: un video già caricato può diventare il Canvas."""

from __future__ import annotations

import io
import subprocess

import pytest

from app.config import get_settings
from app.models import Track
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


def _mp4(path, size="720x1280", seconds=4):
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=blue:s={size}:r=24",
            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-threads", "1", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def track(db_session):
    row = Track(title="Con video", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def vertical(archive_env):
    return _mp4(archive_env / "vert.mp4")


@pytest.fixture
def landscape(archive_env):
    return _mp4(archive_env / "land.mp4", size="1280x720")


def _store(db_session, user, track, data, role="video"):
    media = archive.store(
        db_session, track.id, user.id, role, io.BytesIO(data), "clip.mp4"
    )
    db_session.commit()
    return media


# ── chi può diventare Canvas ────────────────────────────────────────────────


def test_a_vertical_video_can(db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    ok, reason = archive.can_become_canvas(media)
    assert ok, reason


def test_a_landscape_video_cannot_and_says_why(db_session, user, track, landscape):
    media = _store(db_session, user, track, landscape)
    ok, reason = archive.can_become_canvas(media)
    assert ok is False
    assert "9:16" in reason


def test_a_video_out_of_duration_can_still_become_one(
    db_session, user, track, archive_env
):
    """Durata fuori soglia e' un avviso, non un rifiuto: l'app mobile taglia."""
    media = _store(db_session, user, track, _mp4(archive_env / "lungo.mp4", seconds=20))
    assert archive.can_become_canvas(media)[0] is True


def test_a_deleted_file_cannot(db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    archive.delete(db_session, media, user.id)
    assert archive.can_become_canvas(media)[0] is False


# ── la conversione ──────────────────────────────────────────────────────────


def test_the_role_changes_without_touching_the_file(db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    before = (media.version, media.sha256, media.size_bytes, media.storage_path)
    archive.set_role(db_session, media, "canvas", user.id)
    db_session.commit()
    assert media.role == "canvas"
    assert (media.version, media.sha256, media.size_bytes, media.storage_path) == before


def test_becoming_a_canvas_records_the_profile(db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    archive.set_role(db_session, media, "canvas", user.id)
    assert media.technical.get("profile")


def test_going_back_to_video_drops_the_canvas_notes(
    db_session, user, track, archive_env
):
    media = _store(db_session, user, track, _mp4(archive_env / "lungo.mp4", seconds=20))
    archive.set_role(db_session, media, "canvas", user.id)
    assert media.technical.get("canvas_warning")
    archive.set_role(db_session, media, "video", user.id)
    assert "canvas_warning" not in media.technical
    assert "profile" not in media.technical


def test_a_landscape_video_is_refused(db_session, user, track, landscape):
    media = _store(db_session, user, track, landscape)
    with pytest.raises(archive.ArchiveError):
        archive.set_role(db_session, media, "canvas", user.id)


def test_a_master_does_not_change_role(db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    media.role = "master"
    db_session.commit()
    with pytest.raises(archive.ArchiveError):
        archive.set_role(db_session, media, "canvas", user.id)


# ── dalla scheda ────────────────────────────────────────────────────────────


def test_the_command_appears_only_when_it_can(
    logged_client, db_session, user, track, vertical, landscape
):
    good = _store(db_session, user, track, vertical)
    bad = _store(db_session, user, track, landscape)
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-media-id="{good.id}"' in page
    assert "Usa come Canvas" in page
    assert "Non utilizzabile come Canvas" in page
    assert f'data-media-role="canvas" data-media-id="{bad.id}"' not in page


def test_canvas_card_keeps_warning_short(
    logged_client, db_session, user, track, archive_env
):
    media = _store(
        db_session, user, track, _mp4(archive_env / "15s.mp4", seconds=15), role="canvas"
    )
    page = logged_client.get(f"/brani/{track.id}").text
    assert media.technical["canvas_warning"]
    assert "Da adattare" in page
    panel = page.split('id="video-files"')[1].split("</section>")[0]
    assert "Carica questa versione da Spotify" not in panel
    assert "Non è un Canvas" not in page


def test_the_tab_says_what_is_missing(logged_client, track):
    assert "Manca il Canvas per la consegna" in logged_client.get(
        f"/brani/{track.id}"
    ).text


def test_the_notice_goes_once_there_is_a_canvas(
    logged_client, db_session, user, track, vertical
):
    _store(db_session, user, track, vertical, role="canvas")
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Manca il Canvas per la consegna" not in page


def test_converting_from_the_route_completes_the_tab(
    logged_client, db_session, user, track, vertical
):
    media = _store(db_session, user, track, vertical)
    status = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]
    assert status["video"]["code"] == "todo"

    done = logged_client.post(
        f"/api/catalog/media/{media.id}/ruolo",
        json={"role": "canvas"},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert done.status_code == 200, done.text
    db_session.expire_all()
    status = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]
    assert status["video"]["code"] == "ready"


def test_the_route_needs_a_session(logged_client, db_session, user, track, vertical):
    media = _store(db_session, user, track, vertical)
    logged_client.cookies.clear()
    refused = logged_client.post(
        f"/api/catalog/media/{media.id}/ruolo", json={"role": "canvas"}
    )
    assert refused.status_code in (401, 403)
