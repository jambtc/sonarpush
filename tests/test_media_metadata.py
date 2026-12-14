"""Real exports: private tags never leave the server, signals remain intact."""

import hashlib
import io
import json
import subprocess
from datetime import timedelta

import pytest
from PIL import Image, PngImagePlugin

from app.config import get_settings
from app.models import Asset, AssetKind, AssetState, GenerationJob, Track
from app.services import generation as g
from app.services import media_metadata as metadata
from app.services import vault

MARKER = "made with suno; private-generation-id"


@pytest.fixture(autouse=True)
def private_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_vault_path", str(tmp_path / "vault"))


def run(*args):
    return subprocess.run(
        list(args), capture_output=True, check=True, timeout=30
    ).stdout


def probe(path):
    return json.loads(run(
        "ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(path),
    ))


def exported(source, mime, destination, tags=None):
    original = source.read_bytes()
    with metadata.open_export(source, mime, tags) as stream:
        destination.write_bytes(stream.read())
    assert source.read_bytes() == original
    assert MARKER.encode() not in destination.read_bytes()
    return destination


@pytest.mark.parametrize("suffix,mime,codec", [
    ("wav", "audio/wav", "pcm_s24le"),
    ("flac", "audio/flac", "flac"),
    ("mp3", "audio/mpeg", "libmp3lame"),
    ("m4a", "audio/mp4", "aac"),
    ("aiff", "audio/aiff", "pcm_s16be"),
    ("wma", "audio/x-ms-wma", "wmav2"),
])
def test_audio_removes_all_inherited_tags_without_reencoding(
    tmp_path, suffix, mime, codec
):
    source = tmp_path / f"source.{suffix}"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=0.4", "-c:a", codec,
        "-metadata", f"comment={MARKER}", "-metadata", "artist=Wrong artist",
        "-metadata:s:a", f"title={MARKER}", str(source))
    target = exported(source, mime, tmp_path / f"clean.{suffix}")
    data = probe(target)
    tags = [data["format"].get("tags", {})]
    tags += [s.get("tags", {}) for s in data["streams"]]
    for values in tags:
        assert not ({"comment", "artist", "title", "encoder"} & set(values))
    assert data["streams"][0]["codec_name"] == probe(source)["streams"][0]["codec_name"]
    # Decoded samples, not file hashes (containers change on stripping).
    def samples(path):
        return run("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
                   "-c:a", "pcm_s32le", "-f", "s32le", "pipe:1")
    assert samples(target) == samples(source)


def test_video_removes_global_and_stream_tags_and_preserves_packets(tmp_path):
    source = tmp_path / "source.mp4"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "color=c=red:s=90x160:d=0.3", "-c:v", "libx264", "-threads", "1",
        "-metadata", f"comment={MARKER}", "-metadata:s:v", f"title={MARKER}",
        str(source))
    target = exported(source, "video/mp4", tmp_path / "clean.mp4")
    assert "encoder" not in probe(target)["format"].get("tags", {})
    def frames(path):
        return run("ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "pipe:1")
    assert frames(target) == frames(source)


@pytest.mark.parametrize("suffix,mime", [
    ("png", "image/png"), ("jpg", "image/jpeg"), ("webp", "image/webp"),
])
def test_images_remove_exif_comments_and_text(tmp_path, suffix, mime):
    image = Image.new("RGB", (80, 60), "red")
    exif = Image.Exif()
    exif[270] = MARKER
    exif[315] = "Wrong artist"
    exif[274] = 6
    source = tmp_path / f"source.{suffix}"
    options = {"exif": exif.tobytes()}
    if suffix == "png":
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", MARKER)
        options["pnginfo"] = info
    image.save(source, **options)
    target = exported(source, mime, tmp_path / f"clean.{suffix}")
    with Image.open(target) as cleaned:
        assert cleaned.size == (60, 80)  # apply orientation before stripping it
        assert not cleaned.getexif()
        assert not ({"comment", "exif", "xmp", "icc_profile"} & set(cleaned.info))


def test_only_explicit_mp3_tags_survive(tmp_path):
    source = tmp_path / "source.mp3"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc",
        "-t", "0.2", "-metadata", f"comment={MARKER}", str(source))
    target = exported(source, "audio/mpeg", tmp_path / "clean.mp3", {
        "title": "My song", "artist": "My artist", "date": "2026",
        "comment": "Ignored even if supplied", "encoder": "Ignored",
    })
    assert probe(target)["format"]["tags"] == {
        "title": "My song", "artist": "My artist", "date": "2026",
    }


def test_failure_never_falls_back_to_original(tmp_path):
    source = tmp_path / "invalid.wav"
    source.write_bytes(MARKER.encode())
    with pytest.raises(metadata.MetadataError):
        metadata.open_export(source, "audio/wav")
    with pytest.raises(metadata.MetadataError):
        metadata.open_export(source, "audio/unknown")
    for mime in ("application/pdf", "audio/midi"):
        with metadata.open_export(source, mime) as document:
            assert document.read() == MARKER.encode()


def test_legacy_mp3_asset_uses_only_job_catalog_tags_and_supports_ranges(
    logged_client, db_session, tmp_path
):
    source = tmp_path / "legacy.mp3"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc",
        "-t", "0.2", "-metadata", f"comment={MARKER}", str(source))
    stored = vault.store(io.BytesIO(source.read_bytes()), "legacy.mp3")
    track = Track(title="My song", catalog={})
    db_session.add(track)
    db_session.flush()
    asset = Asset(
        track_id=track.id, original_filename="legacy.mp3", content_type="audio/mpeg",
        size_bytes=stored.size_bytes, sha256=stored.sha256,
        storage_path=str(stored.path), kind=AssetKind.DERIVED,
        state=AssetState.UPLOADED, expires_at=g.now() + timedelta(hours=1),
    )
    db_session.add(asset)
    db_session.flush()
    job = GenerationJob(
        campaign_id=g.material_campaign(db_session, track.id).id,
        output_id=asset.id, kind="mp3_export", key="a" * 64, state="succeeded",
        payload={"tags": {"title": "My song", "artist": "My artist", "year": 2026}},
    )
    db_session.add(job)
    db_session.commit()
    url = f"/api/assets/{asset.id}/export"
    response = logged_client.get(url)
    assert response.status_code == 200
    target = tmp_path / "download.mp3"
    target.write_bytes(response.content)
    assert MARKER.encode() not in response.content
    assert probe(target)["format"]["tags"] == {
        "title": "My song", "artist": "My artist", "date": "2026",
    }
    partial = logged_client.get(url, headers={"Range": "bytes=10-30"})
    assert partial.status_code == 206
    assert partial.content == response.content[10:31]
    assert stored.path.read_bytes() == source.read_bytes()
    # A non-MP3-export asset may not keep tags, even when its content is MP3.
    job.kind = "clip"
    db_session.commit()
    response = logged_client.get(url)
    target.write_bytes(response.content)
    assert not probe(target)["format"].get("tags")
    stored.path.write_bytes(b"invalid file")
    asset.sha256 = hashlib.sha256(b"invalid file").hexdigest()
    db_session.commit()
    assert logged_client.get(url).status_code == 409


@pytest.mark.parametrize("palette", [False, True])
def test_png_preserves_transparency_and_pixels(tmp_path, palette):
    source = tmp_path / "alpha.png"
    image = Image.new("RGBA", (60, 40), (100, 150, 200, 0))
    image.putpixel((10, 10), (30, 60, 90, 255))
    if palette:
        image = image.convert("P")
    image.save(source)
    target = exported(source, "image/png", tmp_path / "clean.png")
    with Image.open(source) as before, Image.open(target) as after:
        assert after.convert("RGBA").tobytes() == before.convert("RGBA").tobytes()


def test_tagged_mp3_preserves_selected_cover(tmp_path):
    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (64, 64), "blue").save(cover)
    source = tmp_path / "covered.mp3"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc",
        "-i", str(cover), "-t", "0.2", "-map", "0:a", "-map", "1:v",
        "-c:v", "mjpeg", "-disposition:v", "attached_pic",
        "-metadata", f"comment={MARKER}", str(source))
    clean = exported(source, "audio/mpeg", tmp_path / "tagged.mp3", {"title": "My song"})
    data = probe(clean)
    assert data["format"]["tags"] == {"title": "My song"}
    assert any(s["disposition"].get("attached_pic") for s in data["streams"])
    raw = exported(source, "audio/mpeg", tmp_path / "raw.mp3")
    assert not probe(raw)["format"].get("tags")
    assert all(s["codec_type"] == "audio" for s in probe(raw)["streams"])
