"""SIP-0073: normal videos in both renderers and safe Canvas adaptation."""

from __future__ import annotations

import io
import json
import subprocess

import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import GenerationJob, Track, TrackMedia
from app.services import canvas_adapt, promo_video
from app.services import track_archive as archive
from app.services.generation_runner import execute
from tests.conftest import _csrf_from
from tests.test_promo_video import _materials


@pytest.fixture
def media(db_session, user, tmp_path, monkeypatch):
    settings = get_settings()
    for key in ("sp_track_archive_path", "sp_vault_path", "sp_artwork_path"):
        monkeypatch.setattr(settings, key, str(tmp_path / key))
    monkeypatch.setattr(settings, "sp_promo_video_resolution", "720x1280")
    audio_data, photo_data = _materials(tmp_path)
    path = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:duration=4",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-c:a",
            "aac",
            "-metadata",
            "comment=original-private-tag",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    track = Track(title="Video nuovo", catalog={"artist": "Autore"})
    db_session.add(track)
    db_session.flush()
    audio = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(audio_data), "master.wav"
    )
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_data), "photo.jpg"
    )
    with path.open("rb") as stream:
        video = archive.store(
            db_session, track.id, user.id, "video", stream, "original.mp4"
        )
    db_session.commit()
    return track, audio, photo, video


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def run(db_session, job):
    db_session.commit()
    execute(sessionmaker(bind=db_session.get_bind(), expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    return db_session.get(TrackMedia, job.output_media_id)


def probe(media):
    return json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(archive.media_path(media)),
            ]
        )
    )


@pytest.mark.parametrize("youtube", [False, True])
def test_normal_video_renders_with_only_master_audio(db_session, user, media, youtube):
    track, audio, photo, video = media
    original = archive.media_path(video).read_bytes()
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        None if youtube else video,
        photo,
        0,
        6,
        "spotify",
        "LISTEN",
        user.id,
        youtube=youtube,
        canvas=video if youtube else None,
        sequence="single" if youtube else None,
    )
    result = run(db_session, job)
    report = probe(result)
    streams = report["streams"]
    assert len([s for s in streams if s["codec_type"] == "audio"]) == 1
    assert abs(float(report["format"]["duration"]) - (7 if youtube else 6)) < 0.15
    assert archive.media_path(video).read_bytes() == original
    pcm = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(archive.media_path(result)),
            "-t",
            "1",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "-",
        ]
    )
    samples = np.frombuffer(pcm, dtype="<i2")
    peak = np.argmax(np.abs(np.fft.rfft(samples))) * 8000 / len(samples)
    assert abs(peak - 440) < 5  # uploaded video has 220 Hz, master has 440 Hz


@pytest.mark.parametrize("mode", ["crop", "contain"])
def test_canvas_adaptation_is_silent_and_preserves_original(
    logged_client, db_session, user, media, mode
):
    track, audio, photo, video = media
    original = archive.media_path(video).read_bytes()
    job = canvas_adapt.enqueue(
        db_session, video, user.id, start=0.5, duration=3, mode=mode, focal_x=0.2
    )
    assert (
        canvas_adapt.enqueue(
            db_session, video, user.id, start=0.5, duration=3, mode=mode, focal_x=0.2
        ).id
        == job.id
    )
    result = run(db_session, job)
    assert result.id != video.id and result.role == "canvas"
    streams = probe(result)["streams"]
    assert len(streams) == 1 and streams[0]["codec_type"] == "video"
    assert (streams[0]["width"], streams[0]["height"]) == (576, 1024)
    assert abs(float(streams[0]["duration"]) - 3) < 0.1
    assert result.technical["canvas_recipe"]["mode"] == mode
    assert "original-private-tag" not in json.dumps(probe(result))
    assert archive.media_path(video).read_bytes() == original
    assert not result.technical.get("canvas_warning")
    page = logged_client.get(f"/brani/{track.id}").text
    gallery = page.split('class="canvas-sources"', 1)[1].split("</section>", 1)[0]
    cards = gallery.split('<article class="video-result"')[1:]
    assert len(cards) == 2
    for card, item in zip(cards, (result, video), strict=True):
        assert f'href="/api/catalog/media/{item.id}/download"' in card
        assert 'class="video-download"' in card
        assert f'data-delete-media="{item.id}"' in card
    assert "muted loop" in cards[0]
    assert f'data-canvas-adapt="{video.id}"' in cards[1]


def test_canvas_adapt_api_validation_dedupe_and_progress(
    logged_client, db_session, user, media, monkeypatch
):
    track, audio, photo, video = media
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    endpoint = f"/api/catalog/media/{video.id}/adapt-canvas"
    body = {"start": 0.5, "duration": 3}
    assert logged_client.post(endpoint, json=body).status_code == 400
    csrf = headers(logged_client)
    for bad in (
        {"duration": 2},
        {"start": -1},
        {"focal_x": 2},
        {"mode": "custom;movie=x"},
    ):
        assert (
            logged_client.post(endpoint, json={**body, **bad}, headers=csrf).status_code
            == 422
        )
    assert (
        logged_client.post(endpoint, json={**body, "start": 3}, headers=csrf).status_code
        == 409
    )
    assert (
        logged_client.post(
            f"/api/catalog/media/{photo.id}/adapt-canvas", json=body, headers=csrf
        ).status_code
        == 409
    )
    response = logged_client.post(endpoint, json=body, headers=csrf)
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "canvas_adapt" and response.json()["progress"] == 0
    assert (
        logged_client.post(endpoint, json=body, headers=csrf).json()["id"]
        == response.json()["id"]
    )
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Audio dei video" not in page
    assert f'class="art-workspace" data-canvas-adapt="{video.id}"' in page
    editor = page.split(f'data-canvas-adapt="{video.id}"', 1)[1].split("</form>", 1)[0]
    assert editor.index("data-adapt-preview") < editor.index('name="start"')
    assert f'data-generation-job="{response.json()["id"]}"' in page
    cancelled = logged_client.post(
        f'/api/generation-jobs/{response.json()["id"]}/cancel', json={}, headers=csrf
    )
    assert (
        cancelled.status_code == 200 and cancelled.json()["state"] == "cancel_requested"
    )


def test_adaptation_refuses_changed_source(db_session, user, media):
    _, _, _, video = media
    job = canvas_adapt.enqueue(db_session, video, user.id, duration=3)
    video.sha256 = "f" * 64
    db_session.commit()
    execute(sessionmaker(bind=db_session.get_bind(), expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "cancelled" and job.output_media_id is None


def test_media_galleries_include_uploaded_videos_and_protect_track_sources(
    logged_client, db_session, user, media, monkeypatch
):
    track, audio, photo, video = media
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    csrf = headers(logged_client)
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-promo-video-url="/api/catalog/media/{video.id}/preview"' in page
    assert f'data-video-url="/api/catalog/media/{video.id}/preview"' in page
    for suffix, body in (
        ("promo-video", {"image_id": video.id, "duration": 6}),
        ("youtube-video", {"canvas_id": video.id, "sequence": "single"}),
    ):
        endpoint = f"/api/catalog/tracks/{track.id}/{suffix}"
        result = logged_client.post(endpoint, json=body, headers=csrf)
        assert result.status_code == 200, result.text
        foreign = Track(title="Altro", catalog={})
        db_session.add(foreign)
        db_session.flush()
        video.track_id = foreign.id
        db_session.commit()
        assert logged_client.post(endpoint, json=body, headers=csrf).status_code == 409
        video.track_id = track.id
        db_session.commit()


def test_phone_rotation_is_preserved_in_layout_and_normalized_for_canvas(
    db_session, user, media, tmp_path
):
    track, _, _, video = media
    rotated = tmp_path / "phone.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-display_rotation",
            "90",
            "-i",
            str(archive.media_path(video)),
            "-c",
            "copy",
            str(rotated),
        ],
        check=True,
    )
    with rotated.open("rb") as stream:
        source = archive.store(
            db_session, track.id, user.id, "video", stream, "phone.mp4"
        )
    db_session.commit()
    assert promo_video._canvas_size(source) == [382, 680]
    result = run(
        db_session, canvas_adapt.enqueue(db_session, source, user.id, duration=3)
    )
    assert result.role == "canvas" and result.technical["width"] == 576
    assert not result.technical.get("canvas_warning")


@pytest.mark.parametrize("attached", [True, False])
def test_upload_video_distinguishes_cover_art_from_second_movie(
    media, logged_client, tmp_path, attached
):
    from PIL import Image

    track, _, _, video = media
    cover = tmp_path / "embedded.jpg"
    Image.new("RGB", (64, 64), "red").save(cover)
    path = tmp_path / "with-extra-stream.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(archive.media_path(video)),
            "-i", str(cover if attached else archive.media_path(video)),
            "-map", "0", "-map", "1:v:0", "-c", "copy",
            "-disposition:v:1", "attached_pic" if attached else "0", str(path),
        ],
        check=True,
    )
    with path.open("rb") as stream:
        response = logged_client.post(
            f"/api/catalog/tracks/{track.id}/media",
            headers=headers(logged_client),
            data={"role": "video"},
            files={"file": ("with-extra-stream.mp4", stream, "video/mp4")},
        )
    if attached:
        assert response.status_code == 200, response.text
        assert response.json()["technical"]["width"] == 640
    else:
        assert response.status_code == 409, response.text
        assert "Formato reale non ammesso" in response.text
