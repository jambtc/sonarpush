"""SIP-0099: promotional video, YouTube video and Canvas, each with one name."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.config import get_settings
from app.models import Track, TrackMedia
from app.services import video_kinds


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    monkeypatch.setattr(settings, "tz", "Europe/Rome")
    (tmp_path / "archive").mkdir()
    # The videos below are dated: freeze the clock so they never expire.
    monkeypatch.setattr(
        "app.services.track_archive.g.now",
        lambda: datetime(2026, 12, 22, 18, 0, tzinfo=UTC),
    )
    return tmp_path


@pytest.fixture
def track(db_session):
    row = Track(title="Video", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def _video(session, user, track, folder, name, role="video", version=1, **technical):
    path = folder / "archive" / name
    path.write_bytes(b"video")
    media = TrackMedia(
        track_id=track.id,
        role=role,
        version=version,
        original_filename=name,
        content_type="video/mp4",
        size_bytes=5,
        sha256="b" * 64,
        technical=technical,
        storage_path=str(path),
        uploader_id=user.id,
        created_at=datetime(2026, 12, 22, 17, 40, tzinfo=UTC),
    )
    session.add(media)
    session.commit()
    return media


def _section(page: str, anchor: str) -> str:
    return page.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


def test_the_video_tabs_use_one_name_each(logged_client, track):
    page = logged_client.get(f"/brani/{track.id}").text
    index = page.split('data-section-index="video-sections"', 1)[1].split("</div>", 1)[0]
    assert ">Video promozionale</button>" in index
    assert ">Video YouTube</button>" in index
    assert ">Canvas Spotify</button>" in index


def test_generated_videos_show_format_duration_and_expiry(
    logged_client, db_session, user, track, archive_env
):
    _video(
        db_session,
        user,
        track,
        archive_env,
        "promo.mp4",
        width=1080,
        height=1920,
        duration=15.0,
        promo_video={"duration": 15},
    )
    _video(
        db_session,
        user,
        track,
        archive_env,
        "yt.mp4",
        version=2,
        width=1920,
        height=1080,
        duration=213.4,
        youtube_video={"duration": 213.4},
    )
    page = logged_client.get(f"/brani/{track.id}").text
    promo = _section(page, "video-promotion")
    assert "MP4 · 1080 × 1920 · 15 s" in promo
    assert "Disponibile fino al 23/12/2026 18:40" in promo
    assert 'aria-label="Video promozionale · v1"' in promo
    assert "Rigenera video promozionale" in promo
    youtube = _section(page, "video-youtube")
    assert "MP4 · 1920 × 1080 · 3:33" in youtube
    assert 'aria-label="Video YouTube · v2"' in youtube
    assert "Rigenera video YouTube" in youtube


def test_without_a_video_the_button_generates(logged_client, track):
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Genera video promozionale" in page
    assert "Rigenera video promozionale" not in page


def test_the_canvas_is_muted_and_does_not_expire(
    logged_client, db_session, user, track, archive_env
):
    _video(
        db_session,
        user,
        track,
        archive_env,
        "canvas.mp4",
        role="canvas",
        width=720,
        height=1280,
        duration=6.0,
    )
    files = _section(logged_client.get(f"/brani/{track.id}").text, "video-files")
    assert "MP4 · 720 × 1280 · 6 s" in files
    assert "Senza audio" in files
    assert "Disponibile fino al" not in files


def test_post_media_names_generated_videos_like_the_video_tab(
    logged_client, db_session, user, track, archive_env
):
    _video(
        db_session,
        user,
        track,
        archive_env,
        "promo.mp4",
        width=1080,
        height=1920,
        duration=15.0,
        promo_video={"duration": 15},
    )
    _video(
        db_session,
        user,
        track,
        archive_env,
        "yt.mp4",
        version=2,
        width=1920,
        height=1080,
        duration=200.0,
        youtube_video={"duration": 200},
    )
    page = logged_client.get(f"/brani/{track.id}").text
    kit = page.split('id="promozione"', 1)[1].split("</section>", 1)[0]
    assert "<strong>Video promozionale</strong>" in kit
    assert "<strong>Video YouTube</strong>" in kit


@pytest.mark.parametrize(
    ("seconds", "label"),
    [(None, ""), (0, ""), (6.4, "6 s"), (59.6, "1:00"), (213, "3:33")],
)
def test_duration_label(seconds, label):
    assert video_kinds.duration_label(seconds) == label
