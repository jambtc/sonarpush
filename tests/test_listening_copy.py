"""Copia d'ascolto MP3 del master attivo (SIP-0086)."""

from __future__ import annotations

import fcntl
import io
import subprocess
import wave
from datetime import UTC, datetime

import pytest

from app.config import get_settings
from app.models import Track, TrackMedia
from app.services import audio_preview, track_collections, track_deletion
from app.services import track_archive as archive


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


def test_asking_about_a_copy_never_writes(tmp_path, monkeypatch):
    """Track lists ask on every page; CI has no writable artwork folder."""
    missing = tmp_path / "missing" / "artwork"
    monkeypatch.setattr(get_settings(), "sp_artwork_path", str(missing))

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(missing))

    monkeypatch.setattr(audio_preview.Path, "mkdir", refuse)
    media = TrackMedia(sha256="a" * 64, role="master", content_type="audio/wav")
    assert audio_preview.listening_ready(media) is False
    assert len(audio_preview.cached_paths(media)) == 3
    audio_preview.forget(media)
    assert not missing.exists()


def _wav(frames: int = 44100 * 2, level: int = 0x10) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(bytes([level, 0, level, 0]) * frames)
    return out.getvalue()


@pytest.fixture
def track(db_session):
    row = Track(title="Brano ascolto", catalog={"artist": "Duo"})
    db_session.add(row)
    db_session.commit()
    return row


def _master(session, user, track, data=None, name="m.wav"):
    media = archive.store(
        session, track.id, user.id, "master", io.BytesIO(data or _wav()), name
    )
    session.commit()
    return media


def _stem(session, user, track):
    media = archive.store(session, track.id, user.id, "stem", io.BytesIO(_wav()), "v.wav")
    session.commit()
    return media


def _duration(path) -> float:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return float(out)


# ── la copia ────────────────────────────────────────────────────────────────────────


def test_copy_is_lighter_and_lasts_the_same(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    copy = audio_preview.listening_copy(master)
    assert copy.name.startswith(audio_preview.LISTEN_PREFIX)
    assert copy.stat().st_size < master.size_bytes
    original = _duration(archive.media_path(master))
    assert _duration(copy) == pytest.approx(original, abs=0.2)


def test_copy_is_made_once(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    stamp = audio_preview.listening_copy(master).stat().st_mtime_ns
    assert audio_preview.listening_copy(master).stat().st_mtime_ns == stamp


def test_copy_is_not_the_stem_preview(db_session, user, track, archive_env):
    """Bitrate e nome diversi: la via degli stem (SIP-0040) non cambia."""
    master = _master(db_session, user, track)
    assert audio_preview.listening_path(master) != audio_preview.cached_path(master)
    assert audio_preview.LISTEN_BITRATE_KBPS == 320


def test_only_masters_get_a_copy(db_session, user, track, archive_env):
    stem = _stem(db_session, user, track)
    with pytest.raises(audio_preview.AudioPreviewError):
        audio_preview.listening_copy(stem)


def test_an_mp3_master_is_played_as_it_is(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    master.content_type = "audio/mpeg"
    assert not audio_preview.needs_listening_copy(master)
    assert track_collections.listening_url(master) == (
        f"/api/catalog/media/{master.id}/preview"
    )


# ── dove si ascolta ─────────────────────────────────────────────────────────────────


def test_lists_use_the_master_until_the_copy_is_ready(
    db_session, user, track, archive_env
):
    master = _master(db_session, user, track)
    before = track_collections.track_payload(db_session, track)["audio_url"]
    assert before == f"/api/catalog/media/{master.id}/preview"
    audio_preview.listening_copy(master)
    after = track_collections.track_payload(db_session, track)["audio_url"]
    assert after == f"/api/catalog/media/{master.id}/listen"


def test_the_track_list_plays_the_copy(
    logged_client, db_session, user, track, archive_env
):
    master = _master(db_session, user, track)
    audio_preview.listening_copy(master)
    page = logged_client.get("/")
    assert f'data-play-url="/api/catalog/media/{master.id}/listen"' in page.text


def test_the_listen_route_needs_a_session_and_seeks(
    client, logged_client, db_session, user, track, archive_env
):
    master = _master(db_session, user, track)
    url = f"/api/catalog/media/{master.id}/listen"
    full = logged_client.get(url)
    assert full.status_code == 200
    assert full.headers["content-type"] == "audio/mpeg"
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["cache-control"] == "private, no-store"
    partial = logged_client.get(url, headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206 and len(partial.content) == 100
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_the_listen_route_refuses_stems(
    logged_client, db_session, user, track, archive_env
):
    stem = _stem(db_session, user, track)
    assert logged_client.get(f"/api/catalog/media/{stem.id}/listen").status_code == 409


def test_download_still_serves_the_lossless_master(
    logged_client, db_session, user, track, archive_env
):
    data = _wav()
    master = _master(db_session, user, track, data)
    audio_preview.listening_copy(master)
    assert logged_client.get(f"/api/catalog/media/{master.id}/download").content == data


# ── pulizia ────────────────────────────────────────────────────────────────────────


def test_copy_goes_with_its_master(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    copy = audio_preview.listening_copy(master)
    archive.delete(db_session, master, user.id)
    db_session.commit()
    assert not copy.exists()


def test_copy_goes_with_its_track(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    copy = audio_preview.listening_copy(master)
    track.closed_at = datetime.now(UTC)
    db_session.commit()
    db_session.refresh(track)
    plan = track_deletion.prepare(db_session, track, user.id, track.updated_at)
    try:
        assert not copy.exists()
        assert copy in [item.original for item in plan.files]
    finally:
        plan.restore()


# ── il giro del worker ────────────────────────────────────────────────────────────


def test_sweep_prepares_the_active_master(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    result = audio_preview.prepare_listening_copies(db_session)
    assert result["created"] == 1
    assert audio_preview.listening_ready(master)
    assert audio_preview.prepare_listening_copies(db_session)["created"] == 0


def test_sweep_drops_the_copy_of_a_replaced_master(db_session, user, track, archive_env):
    old = _master(db_session, user, track)
    audio_preview.prepare_listening_copies(db_session)
    old_copy = audio_preview.listening_path(old)
    assert old_copy.exists()
    new = _master(db_session, user, track, _wav(level=0x20), "m2.wav")
    assert track.selected_master_media_id == new.id
    result = audio_preview.prepare_listening_copies(db_session)
    assert result["created"] == 1 and result["removed"] == 1
    assert not old_copy.exists()
    assert audio_preview.listening_ready(new)


def test_sweep_respects_its_time_budget(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    result = audio_preview.prepare_listening_copies(db_session, budget_seconds=0)
    assert result["created"] == 0 and result["pending"] == 1
    assert not audio_preview.listening_ready(master)


def test_one_sweep_at_a_time(db_session, user, track, archive_env):
    master = _master(db_session, user, track)
    with open(audio_preview.cache_root() / ".listen.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = audio_preview.prepare_listening_copies(db_session)
    assert result["busy"] == 1 and result["created"] == 0
    assert not audio_preview.listening_ready(master)


def test_a_broken_master_does_not_stop_the_others(
    db_session, user, track, archive_env, monkeypatch
):
    other = Track(title="Altro", catalog={})
    db_session.add(other)
    db_session.commit()
    first = _master(db_session, user, track)
    second = _master(db_session, user, other, _wav(level=0x30), "o.wav")
    real = audio_preview._encode

    def flaky(media, target, bitrate):
        if media.id == first.id:
            raise audio_preview.AudioPreviewError("rotto")
        real(media, target, bitrate)

    monkeypatch.setattr(audio_preview, "_encode", flaky)
    result = audio_preview.prepare_listening_copies(db_session)
    assert result["failed"] == 1 and result["created"] == 1
    assert audio_preview.listening_ready(second)


def test_the_worker_runs_the_sweep_every_minute():
    from app.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["listening-copies"]
    assert entry["task"] == "app.workers.tasks.prepare_listening_copies"
    assert entry["schedule"] == 60.0
