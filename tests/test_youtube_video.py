"""SIP-0072: full-track local YouTube video and protected media inputs."""

from __future__ import annotations

import io
import json
import subprocess

import pytest
from PIL import Image
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import GenerationJob, Track, TrackMedia
from app.services import promo_video
from app.services import track_archive as archive
from app.services.generation_runner import execute
from tests.conftest import _csrf_from
from tests.test_promo_video import _materials


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


@pytest.fixture
def materials(db_session, user, archive_env):
    audio_bytes, image_bytes = _materials(archive_env)
    track, other = (
        Track(title="L'estate 100%", catalog={"artist": "Caffè Blu"}),
        Track(title="Altro", catalog={}),
    )
    db_session.add_all([track, other])
    db_session.flush()
    audio = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(audio_bytes), "master.wav"
    )
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(image_bytes), "centro.jpg"
    )
    background = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(image_bytes), "sfondo.jpg"
    )
    foreign = archive.store(
        db_session, other.id, user.id, "photo", io.BytesIO(image_bytes), "altro.jpg"
    )
    db_session.commit()
    return track, audio, photo, background, foreign


def test_http_inputs_provenance_dedupe_and_panel(
    logged_client, db_session, materials, monkeypatch
):
    track, audio, photo, background, foreign = materials
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    endpoint = f"/api/catalog/tracks/{track.id}/youtube-video"
    body = {
        "image_id": photo.id,
        "background_image_id": background.id,
        "color": "#12abEF",
        "background_blur": 45,
        "show_title": False,
    }
    assert logged_client.post(endpoint, json=body).status_code == 400
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    for invalid in (
        {"color": "red;movie=x"},
        {"image_id": -1},
        {"background_blur": -1},
        {"background_blur": 61},
        {"generated_youtube": True},
    ):
        assert (
            logged_client.post(
                endpoint, json={**body, **invalid}, headers=headers
            ).status_code
            == 422
        )
    for field in ("image_id", "background_image_id"):
        assert (
            logged_client.post(
                endpoint, json={**body, field: foreign.id}, headers=headers
            ).status_code
            == 409
        )
    response = logged_client.post(endpoint, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "youtube_video"
    assert (
        logged_client.post(endpoint, json=body, headers=headers).json()["id"]
        == response.json()["id"]
    )
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["duration"] == audio.technical["duration"]
    assert job.payload["background_blur"] == 45
    assert job.payload["width"] == 1920 and job.payload["height"] == 1080
    assert job.payload["color"] == "#12ABEF" and job.payload["show_title"] is False
    page = logged_client.get(f"/brani/{track.id}").text
    assert 'data-section="video-youtube"' in page
    panel = page.split('id="video-youtube"')[1].split('<section id="diritti"')[0]
    assert (
        f'data-youtube-image="{photo.id}"' in panel
        and f'data-youtube-image="{background.id}"' in panel
    )
    assert 'name="color" value="#12ABEF"' in panel
    assert 'name="background_blur" min="0" max="60" step="1" value="45"' in panel
    assert 'name="overlay_title" maxlength="255" value=""' in panel
    assert f'data-image-url="/api/catalog/media/{photo.id}/thumbnail"' in panel
    assert "data-youtube-play" in panel
    assert "data-youtube-seek" in panel and "data-youtube-mute" in panel
    assert "0:00 / 0:15" in panel
    assert f'data-generation-job="{job.id}"' in panel
    assert "data-job-progress-bar" in panel and "data-job-timer" in panel
    track.selected_master_media_id = None
    db_session.commit()
    assert logged_client.post(endpoint, json=body, headers=headers).status_code == 409
    cancelled = logged_client.post(
        f"/api/generation-jobs/{job.id}/cancel", json={}, headers=headers
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "cancel_requested"
    assert archive.available(audio)


def test_http_requires_login(client, materials):
    track, _, photo, _, _ = materials
    response = client.post(
        f"/api/catalog/tracks/{track.id}/youtube-video",
        json={"image_id": photo.id},
        follow_redirects=False,
    )
    assert response.status_code in (401, 303)


def test_layout_title_color_background_and_constant_graph(archive_env):
    image = archive_env / "cover.png"
    backdrop = archive_env / "background.png"
    Image.new("RGB", (500, 1000), "blue").save(image)
    Image.new("RGB", (1000, 500), "yellow").save(backdrop)
    payload = {
        "artist": "Caffè",
        "title": "100%: [titolo] ' speciale",
        "show_title": True,
        "color": "#FF0000",
    }
    frame = promo_video._youtube_frame(archive_env, image, backdrop, payload)
    with Image.open(frame) as result:
        assert result.size == (1920, 1080)
        assert result.getpixel((960, 400)) == (0, 0, 255)
        assert result.getpixel((100, 100))[0] > 0
        assert result.crop((0, 830, 1920, 915)).getextrema()[0][1] == 255
    payload["show_title"] = False
    frame = promo_video._youtube_frame(archive_env, image, None, payload)
    with Image.open(frame) as result:
        assert result.getpixel((100, 100)) == (0, 0, 0)
        assert result.crop((0, 830, 1920, 915)).getbbox() is None
    graph = promo_video._youtube_filter(archive_env, payload, [0, 1] * 1000)
    assert graph.count("drawbox") == 1 and "showfreqs" in graph
    assert "0.000 drawbox@pulse t 4;" in (archive_env / "border-commands.txt").read_text()
    assert (
        "0.200 drawbox@pulse t 18;" in (archive_env / "border-commands.txt").read_text()
    )


def test_worker_renders_full_track_over_two_minutes(
    logged_client, db_session, user, materials, archive_env
):
    track, old_audio, photo, background, _ = materials
    audio_path = archive_env / "full.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=sin(2*PI*440*t)*(0.1+0.08*sin(2*PI*t)):s=44100:d=125",
            "-c:a",
            "pcm_s16le",
            str(audio_path),
        ],
        check=True,
    )
    with audio_path.open("rb") as stream:
        audio = archive.store(db_session, track.id, user.id, "master", stream, "full.wav")
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        background,
        0,
        6,
        "spotify",
        "",
        user.id,
        youtube=True,
        color="#AABBCC",
    )
    source_bytes = archive.media_path(audio).read_bytes()
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    assert job.payload["progress_percent"] == 100
    output = db_session.get(TrackMedia, job.output_media_id)
    assert output.technical["width"] == 1920 and output.technical["height"] == 1080
    assert abs(output.technical["duration"] - 125) < 0.15
    assert output.technical["youtube_video"]["background_image_id"] == background.id
    assert output.technical["youtube_video"]["color"] == "#AABBCC"
    assert archive.media_path(audio).read_bytes() == source_bytes
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-of",
                "json",
                str(archive.media_path(output)),
            ]
        )
    )
    assert len(probe["streams"]) == 2
    assert probe["streams"][0]["codec_name"] == "h264"
    assert probe["streams"][0]["pix_fmt"] == "yuv420p"
    assert probe["streams"][1]["codec_name"] == "aac"
    assert probe["streams"][1]["sample_rate"] == "48000"
    assert probe["streams"][1]["channels"] == 2
    with pytest.raises(archive.ArchiveError, match="120 secondi"):
        archive.inspect(archive.media_path(output), "video")
    page = logged_client.get(f"/brani/{track.id}").text
    assert 'class="video-results landscape"' in page
    assert 'aria-label="Scarica Video YouTube (MP4) · v' in page
    link = f'class="video-download" href="/api/catalog/media/{output.id}/download"'
    assert link in page
    response = logged_client.get(f"/api/catalog/media/{output.id}/download")
    assert response.status_code == 200
    assert "youtube" in response.headers["content-disposition"]
    assert "estate" in response.headers["content-disposition"]


def test_border_commands_really_animate_with_live_spectrum(archive_env):
    frame = archive_env / "pulse.png"
    Image.new("RGB", (1920, 1080), "black").save(frame)
    graph = promo_video._youtube_filter(archive_env, {"color": "#FFFFFF"}, [0, 1, 0, 1])
    output = archive_env / "pulse.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-filter_complex_threads",
            "1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.8",
            "-loop",
            "1",
            "-i",
            str(frame),
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-map",
            "[aout]",
            "-t",
            "0.8",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            str(output),
        ],
        check=True,
    )
    for timestamp, bright in (("0.08", False), ("0.28", True)):
        png = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                timestamp,
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
        )
        with Image.open(io.BytesIO(png)) as image:
            assert (sum(image.getpixel((614, 400))) > 300) is bright
            assert image.crop((360, 930, 1560, 1040)).getbbox() is not None


def test_changed_image_is_rejected_before_render(
    db_session, user, materials, monkeypatch
):
    track, audio, photo, background, _ = materials
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        background,
        0,
        6,
        "spotify",
        "",
        user.id,
        youtube=True,
    )
    photo.sha256 = "0" * 64
    db_session.commit()
    render = []
    monkeypatch.setattr(promo_video, "_youtube_frame", lambda *args: render.append(True))
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    assert db_session.get(GenerationJob, job.id).state == "failed"
    assert render == []


@pytest.mark.parametrize("title", ["", "Versione acustica: 100%", "   "])
def test_custom_title_can_be_omitted_without_renaming_track(
    logged_client, db_session, materials, monkeypatch, title
):
    track, audio, photo, background, _ = materials
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    response = logged_client.post(
        f"/api/catalog/tracks/{track.id}/youtube-video",
        json={"image_id": photo.id, "title": title},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert response.status_code == 200, response.text
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["title"] == title.strip()
    assert job.payload["show_title"] == bool(title.strip())
    assert job.payload["track_title"] == track.title == "L'estate 100%"
    assert (
        logged_client.get(f"/api/catalog/media/{photo.id}/thumbnail").status_code == 200
    )
    settings = logged_client.get(f"/api/catalog/tracks/{track.id}").json()[
        "youtube_settings"
    ]
    assert settings["title"] == title.strip()


def test_worker_omits_title_and_keeps_track_name_in_download(db_session, user, materials):
    track, audio, photo, background, _ = materials
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        background,
        0,
        6,
        "spotify",
        "",
        user.id,
        youtube=True,
        overlay_title="",
    )
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    output = db_session.get(TrackMedia, job.output_media_id)
    assert output.technical["youtube_video"]["title"] == ""
    assert output.technical["youtube_video"]["show_title"] is False
    assert "estate" in output.original_filename and "youtube" in output.original_filename


def test_background_blur_changes_only_backdrop(archive_env):
    from PIL import ImageChops

    photo = archive_env / "photo.png"
    backdrop = archive_env / "sharp.png"
    Image.new("RGB", (680, 680), "blue").save(photo)
    image = Image.new("RGB", (1920, 1080), "black")
    image.paste("white", (0, 0, 960, 1080))
    image.save(backdrop)
    payload = {
        "artist": "Artista",
        "title": "Titolo",
        "show_title": True,
        "color": "#FFFFFF",
        "background_blur": 0,
    }
    first = Image.open(
        promo_video._youtube_frame(archive_env, photo, backdrop, payload)
    ).copy()
    payload["background_blur"] = 60
    second = Image.open(
        promo_video._youtube_frame(archive_env, photo, backdrop, payload)
    ).copy()
    assert (
        ImageChops.difference(
            first.crop((800, 950, 1120, 1080)), second.crop((800, 950, 1120, 1080))
        ).getbbox()
        is not None
    )
    assert (
        ImageChops.difference(
            first.crop((640, 140, 1280, 780)), second.crop((640, 140, 1280, 780))
        ).getbbox()
        is None
    )


def _canvas_materials(db_session, user, materials, archive_env):
    track, _, photo, background, foreign = materials
    wav = archive_env / "montage.wav"
    clip = archive_env / "loop.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=32",
            "-c:a",
            "pcm_s16le",
            str(wav),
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
            "color=c=green:s=720x1280:r=25:d=2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    with wav.open("rb") as stream:
        audio = archive.store(
            db_session, track.id, user.id, "master", stream, "montage.wav"
        )
    with clip.open("rb") as stream:
        canvas = archive.store(
            db_session, track.id, user.id, "canvas", stream, "loop.mp4"
        )
    raw = io.BytesIO()
    Image.new("RGB", (800, 800), "blue").save(raw, "PNG")
    raw.seek(0)
    final = archive.store(db_session, track.id, user.id, "photo", raw, "final.png")
    db_session.commit()
    return track, audio, photo, background, foreign, canvas, final


def test_canvas_api_validates_sources_and_saves_choices(
    logged_client, db_session, user, materials, archive_env, monkeypatch
):
    track, audio, photo, background, foreign, canvas, final = _canvas_materials(
        db_session, user, materials, archive_env
    )
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    endpoint = f"/api/catalog/tracks/{track.id}/youtube-video"
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    body = {"image_id": photo.id, "canvas_id": canvas.id, "final_image_id": final.id}
    for invalid in (
        {"canvas_id": foreign.id},
        {"canvas_id": photo.id},
        {"final_image_id": canvas.id},
        {"final_image_id": foreign.id},
    ):
        response = logged_client.post(endpoint, json={**body, **invalid}, headers=headers)
        assert response.status_code == 409, response.text
    track.selected_master_media_id = materials[1].id
    db_session.commit()
    short = logged_client.post(endpoint, json=body, headers=headers)
    assert short.status_code == 409 and "25 secondi" in short.text
    track.selected_master_media_id = audio.id
    db_session.commit()
    response = logged_client.post(endpoint, json=body, headers=headers)
    assert response.status_code == 200, response.text
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["canvas_sha256"] == canvas.sha256
    assert job.payload["final_image_id"] == final.id
    assert logged_client.post(endpoint, json=body, headers=headers).json()["id"] == job.id
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-video-url="/api/catalog/media/{canvas.id}/preview"' in page
    assert 'value="canvas" selected' in page
    assert 'value="final" selected' in page
    canvas.sha256 = "f" * 64
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    assert db_session.get(GenerationJob, job.id).state == "failed"


@pytest.mark.parametrize("with_final", [True, False])
def test_worker_renders_canvas_middle_and_final_scene(
    db_session, user, materials, archive_env, with_final
):
    track, audio, photo, background, foreign, canvas, final = _canvas_materials(
        db_session, user, materials, archive_env
    )
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        photo,
        background,
        0,
        6,
        "spotify",
        "",
        user.id,
        youtube=True,
        canvas=canvas,
        final_image=final if with_final else None,
    )
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    output = db_session.get(TrackMedia, job.output_media_id)
    assert abs(output.technical["duration"] - 32) < 0.15
    assert output.technical["youtube_video"]["canvas_id"] == canvas.id
    path = archive.media_path(output)

    def pixel(at, xy=(960, 450)):
        png = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(at),
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
        )
        with Image.open(io.BytesIO(png)) as frame:
            return frame.getpixel(xy)

    # Seven seconds of middle scene from a two-second source: actual looping.
    for at in (15.2, 18.2, 21.8):
        red, green, blue = pixel(at)
        assert green > 90 and red < 30 and blue < 30
        assert pixel(at, (650, 450))[2] > 40  # blurred background, no black padding
        assert max(pixel(at, (760, 450))) > 200  # narrow border beside portrait
    red, green, blue = pixel(22.2)
    if with_final:
        assert blue > 200 and red < 30 and green < 30
    else:
        assert all(
            abs(first - last) < 10
            for first, last in zip(pixel(1), pixel(22.2), strict=True)
        )
    assert pixel(14.8) != pixel(15.2)
    probe = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]
        )
    )
    audio_stream = next(
        stream for stream in probe["streams"] if stream["codec_type"] == "audio"
    )
    assert abs(float(audio_stream["duration"]) - 32) < 0.15


@pytest.mark.parametrize("sequence", ["single", "image_canvas", "canvas_image"])
def test_new_sequence_renders_with_optional_images(
    db_session, user, materials, archive_env, sequence
):
    track, audio, photo, background, foreign, canvas, final = _canvas_materials(
        db_session, user, materials, archive_env
    )
    # Keep the no-initial-image case real; the worker cannot rely on a cover.
    first = photo if sequence == "image_canvas" else None
    ending = final if sequence == "canvas_image" else None
    job = promo_video.enqueue(
        db_session,
        track,
        audio,
        first,
        background,
        0,
        6,
        "spotify",
        "",
        user.id,
        youtube=True,
        canvas=canvas,
        final_image=ending,
        sequence=sequence,
    )
    db_session.commit()
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    media = db_session.get(TrackMedia, job.output_media_id)
    assert abs(media.technical["duration"] - 32) < 0.15
    assert media.technical["youtube_video"]["sequence"] == sequence
    for at in (
        (0.2, 16, 31)
        if sequence == "single"
        else (15.2, 31)
        if sequence == "image_canvas"
        else (0.2, 21)
    ):
        png = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(at),
                "-i",
                str(archive.media_path(media)),
                "-frames:v",
                "1",
                "-threads",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ]
        )
        with Image.open(io.BytesIO(png)) as frame:
            red, green, blue = frame.getpixel((960, 450))
            assert green > 90 and red < 30 and blue < 30
            assert frame.getpixel((650, 450))[2] > 40
            assert max(frame.getpixel((760, 450))) > 200


def test_sequence_validation_and_canvas_only_api(
    logged_client, db_session, user, materials, archive_env, monkeypatch
):
    track, audio, photo, background, foreign, canvas, final = _canvas_materials(
        db_session, user, materials, archive_env
    )
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    endpoint = f"/api/catalog/tracks/{track.id}/youtube-video"
    body = {"sequence": "single", "canvas_id": canvas.id}
    response = logged_client.post(endpoint, json=body, headers=headers)
    assert response.status_code == 200, response.text
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["image_id"] is None
    assert job.payload["canvas_start"] == 0 and job.payload["canvas_end"] == 32
    assert job.payload["canvas_size"] == [382, 680]
    assert 'name="sequence"' in logged_client.get(f"/brani/{track.id}").text
    for invalid in (
        {"image_id": photo.id},
        {"canvas_id": None},
        {"canvas_id": foreign.id},
        {"sequence": "image_canvas"},
        {"sequence": "canvas_image"},
    ):
        bad = logged_client.post(endpoint, json={**body, **invalid}, headers=headers)
        assert bad.status_code == 409, bad.text
    invalid = logged_client.post(
        endpoint, json={**body, "sequence": "other"}, headers=headers
    )
    assert invalid.status_code == 422
    track.selected_master_media_id = materials[1].id
    db_session.commit()
    short_single = logged_client.post(endpoint, json=body, headers=headers)
    assert short_single.status_code == 200, short_single.text
    short_job = db_session.get(GenerationJob, short_single.json()["id"])
    assert short_job.payload["duration"] == 7
    for mode, extra, minimum in (
        ("image_canvas", {"image_id": photo.id}, "15"),
        ("canvas_image", {"final_image_id": final.id}, "10"),
        ("image_canvas_image", {"image_id": photo.id}, "25"),
    ):
        short = logged_client.post(
            endpoint, json={**body, **extra, "sequence": mode}, headers=headers
        )
        assert short.status_code == 409 and minimum in short.text
