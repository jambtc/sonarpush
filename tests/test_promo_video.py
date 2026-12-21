"""SIP-0060: local promotional video from archived track materials."""

from __future__ import annotations

import io
import subprocess

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import promo_video
from app.services import track_archive as archive
from app.services.generation_runner import execute
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_promo_video_duration_sec", 6)
    monkeypatch.setattr(settings, "sp_promo_video_resolution", "720x1280")
    return tmp_path


def _materials(path):
    audio = path / "promo.wav"
    image = path / "promo.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=7",
            "-c:a",
            "pcm_s16le",
            str(audio),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=900x700",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(image),
        ],
        check=True,
    )
    return audio.read_bytes(), image.read_bytes()


def _csrf(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_promo_video_requires_same_track_selected_materials(
    db_session, user, archive_env
):
    audio_bytes, image_bytes = _materials(archive_env)
    track = Track(title="Brano", catalog={"artist": "Artista"})
    other = Track(title="Altro", catalog={})
    db_session.add_all([track, other])
    db_session.flush()
    audio = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(audio_bytes), "a.wav"
    )
    image = archive.store(
        db_session, other.id, user.id, "photo", io.BytesIO(image_bytes), "i.jpg"
    )
    local_image = archive.store(
        db_session,
        track.id,
        user.id,
        "photo",
        io.BytesIO(image_bytes),
        "local.jpg",
    )
    db_session.commit()

    with pytest.raises(
        promo_video.PromoVideoError, match="elemento centrale disponibile"
    ):
        promo_video.enqueue(
            db_session,
            track,
            audio,
            image,
            None,
            0,
            6,
            "spotify",
            "LISTEN TO SPOTIFY",
            user.id,
        )
    with pytest.raises(promo_video.PromoVideoError, match="almeno 6 secondi"):
        promo_video.enqueue(
            db_session,
            track,
            audio,
            local_image,
            None,
            2,
            6,
            "spotify",
            "LISTEN TO SPOTIFY",
            user.id,
        )


def test_promo_video_endpoint_and_dossier_controls(
    logged_client, db_session, user, archive_env, monkeypatch
):
    audio_bytes, image_bytes = _materials(archive_env)
    track = Track(title="Titolo", catalog={"artist": "Artista"})
    db_session.add(track)
    db_session.flush()
    archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(audio_bytes), "a.wav"
    )
    image = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(image_bytes), "i.jpg"
    )
    db_session.commit()
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)

    page = logged_client.get(f"/brani/{track.id}").text
    assert 'data-section="release-data"' in page
    assert 'data-section="release-delivery"' in page
    assert "<details><summary>Registra stato" not in page
    assert 'id="promotion-kit"' in page
    assert 'data-section="video-promotion"' in page
    assert 'data-section-index="video-sections"' in page
    assert "Genera minivideo" not in page
    assert "data-promo-video-form" in page
    assert "data-promo-image-role" in page
    assert "data-promo-preview-url" in page
    assert "data-promo-progress-wrap" in page
    assert 'data-promo-image-role data-media-id="' in page
    promo_select = page.split("data-promo-image-role", 1)[1].split("</select>", 1)[0]
    assert " data-preview=" not in promo_select
    assert "LISTEN TO SPOTIFY" in page
    assert 'name="promo_duration"' in page
    assert 'class="promo-start-control"' in page
    assert 'step="0.1"' in page

    response = logged_client.post(
        f"/api/catalog/tracks/{track.id}/promo-video",
        headers=_csrf(logged_client),
        json={
            "image_id": image.id,
            "background_image_id": image.id,
            "start": 0.5,
            "duration": 6,
            "gradient": "sunset",
            "cta_text": "ASCOLTA ORA",
            "overlay_title": "Titolo breve",
            "background_blur": 12,
        },
    )
    assert response.status_code == 200
    assert response.json()["kind"] == "promo_video"
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["title"] == "Titolo breve"
    assert job.payload["background_blur"] == 12
    assert (
        logged_client.post(
            f"/api/catalog/tracks/{track.id}/promo-video",
            headers=_csrf(logged_client),
            json={"image_id": image.id, "background_blur": 61},
        ).status_code
        == 422
    )
    refreshed = logged_client.get(f"/brani/{track.id}").text
    assert 'name="promo_title" maxlength="100" value="Titolo breve"' in refreshed
    assert 'name="promo_cta_text" value="ASCOLTA ORA"' in refreshed
    assert (
        'name="promo_background_blur" min="0" max="60" step="1" value="12"' in refreshed
    )


def test_each_promo_has_its_own_player_download_and_delete(
    logged_client, db_session, user, archive_env
):
    _, image_bytes = _materials(archive_env)
    track = Track(title="Raccolta video", catalog={"artist": "Artista"})
    db_session.add(track)
    db_session.flush()
    # Basta un piccolo MP4 valido: qui si verifica ordinamento/interazione UI,
    # mentre il test worker sotto verifica il render completo.
    clip = archive_env / "gallery.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=360x640:d=1",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(clip),
        ],
        check=True,
    )
    first = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(clip.read_bytes()), "a.mp4"
    )
    second = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(clip.read_bytes()), "b.mp4"
    )
    for media in (first, second):
        media.technical = {**media.technical, "promo_video": {"image_id": 1}}
    # Un'immagine mantiene disponibile anche il builder nella pagina.
    archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(image_bytes), "i.jpg"
    )
    db_session.commit()

    page = logged_client.get(f"/brani/{track.id}").text
    cards = page.split('<article class="video-result"')[1:]
    assert len(cards) == 2
    for card, media in zip(cards, (second, first), strict=True):
        content = card.split("</article>", 1)[0]
        assert f'src="/api/catalog/media/{media.id}/preview"' in content
        assert f'href="/api/catalog/media/{media.id}/download"' in content
        assert 'class="video-download"' in content
        assert f'data-delete-media="{media.id}"' in content


def test_worker_renders_vertical_promo_video(db_engine, archive_env):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    audio_bytes, image_bytes = _materials(archive_env)
    with factory() as session:
        user = User(email="promo-worker@example.test", password_hash="unused")
        track = Track(title="L'estate 100%", catalog={"artist": "Caffè Blu"})
        session.add_all([user, track])
        session.flush()
        audio = archive.store(
            session, track.id, user.id, "master", io.BytesIO(audio_bytes), "a.wav"
        )
        image = archive.store(
            session, track.id, user.id, "photo", io.BytesIO(image_bytes), "i.jpg"
        )
        job = promo_video.enqueue(
            session,
            track,
            audio,
            image,
            image,
            0.5,
            6,
            "violet",
            "ASCOLTA ORA",
            user.id,
            background_blur=0,
        )
        session.commit()
        job_id = job.id
    try:
        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            assert job.payload["progress_percent"] == 100
            output = session.get(TrackMedia, job.output_media_id)
            assert output.role == "video" and output.content_type == "video/mp4"
            assert output.technical["width"] == 720
            assert output.technical["height"] == 1280
            assert output.technical["audio_streams"] == 1
            assert output.technical["promo_video"]["image_id"]
            assert output.technical["promo_video"]["background_image_id"] == image.id
            assert output.technical["promo_video"]["gradient"] == "violet"
            assert output.technical["promo_video"]["cta_text"] == "ASCOLTA ORA"
            assert output.technical["promo_video"]["background_blur"] == 0
            assert 5.9 <= output.technical["duration"] <= 6.1
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()
