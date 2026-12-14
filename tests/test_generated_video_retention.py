"""Only generated promotional/YouTube MP4 exports expire; source material stays."""

import io
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import ContentDraft, GenerationJob, Track
from app.services import generation as g
from app.services import promo_video, tracklist
from app.services import track_archive as archive
from app.workers import tasks
from tests.test_promo_video import _materials


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


def test_sweep_expires_generated_videos_preserves_inputs_and_regenerates(
    db_session, user, logged_client, archive_env, monkeypatch
):
    track = Track(title="Export temporanei", catalog={"artist": "Artista"})
    db_session.add(track)
    db_session.flush()
    audio_bytes, photo_bytes = _materials(archive_env)
    audio = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(audio_bytes), "originale.wav"
    )
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes), "foto.jpg"
    )
    clip = archive_env / "short.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=360x640:d=4",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(clip),
        ],
        check=True,
    )
    rows = []
    for label in ("promo_video", "youtube_video", "author", "canvas", "fresh"):
        media = archive.store(
            db_session,
            track.id,
            user.id,
            "canvas" if label == "canvas" else "video",
            io.BytesIO(clip.read_bytes()),
            label + ".mp4",
        )
        if label != "author":
            media.technical = {
                **media.technical,
                ("youtube_video" if label == "youtube_video" else "promo_video"): {
                    "image_id": photo.id
                },
            }
        if label != "fresh":
            media.created_at = g.now() - timedelta(hours=25)
        rows.append(media)
    promo = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        None,
        0,
        6,
        "spotify",
        "ASCOLTA",
        user.id,
        background_blur=10,
    )
    promo.state, promo.output_media_id = "succeeded", rows[0].id
    youtube = promo_video.enqueue(
        db_session, track, audio, photo, None, 0, 6, "spotify", "", user.id, youtube=True
    )
    youtube.state, youtube.output_media_id = "succeeded", rows[1].id
    draft = ContentDraft(campaign_id=promo.campaign_id, caption="Testo da conservare")
    db_session.add(draft)
    db_session.commit()
    paths = [Path(media.storage_path) for media in rows]
    source_bytes = archive.media_path(audio).read_bytes()
    source_photo = archive.media_path(photo).read_bytes()
    assert not archive.available(rows[0]) and not archive.available(rows[1])
    assert (
        logged_client.get(f"/api/catalog/media/{rows[0].id}/download").status_code == 409
    )
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    result = tasks.sweep_vault()
    assert result["videos"] == 2
    db_session.expire_all()
    assert not paths[0].exists() and not paths[1].exists()
    assert all(path.exists() for path in paths[2:])
    assert all(
        media.deleted_at is not None and media.storage_path is None for media in rows[:2]
    )
    assert archive.media_path(audio).read_bytes() == source_bytes
    assert archive.media_path(photo).read_bytes() == source_photo
    assert db_session.get(ContentDraft, draft.id).caption == "Testo da conservare"
    assert db_session.get(GenerationJob, promo.id).payload["background_blur"] == 10
    assert tracklist._promotion_ready(db_session, track.id)
    # Even without text/fresh files, successful export history keeps readiness.
    draft.caption = ""
    archive.delete(db_session, rows[4], user.id)
    assert tracklist._promotion_ready(db_session, track.id)
    regenerated = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        None,
        0,
        6,
        "spotify",
        "ASCOLTA",
        user.id,
        background_blur=10,
    )
    assert regenerated.id != promo.id and regenerated.attempt == 2
    assert archive.purge_expired_generated_videos(db_session) == 0
