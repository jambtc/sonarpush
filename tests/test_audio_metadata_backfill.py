"""Historical resolution recovery changes metadata only, with explicit consent."""

import io
import json
import subprocess
from contextlib import contextmanager

import numpy as np
import pytest
import soundfile as sf
from sqlalchemy import func, select

from app.config import get_settings
from app.models import AuditEvent, Track, TrackMedia
from app.services import loudness
from app.services import track_archive as archive


@pytest.fixture
def legacy(db_session, user, tmp_path, monkeypatch):
    settings = get_settings()
    for key in ("sp_track_archive_path", "sp_vault_path", "sp_artwork_path"):
        monkeypatch.setattr(settings, key, str(tmp_path / key))

    def make(suffix="wav"):
        track = Track(title="Historical resolution", catalog={})
        db_session.add(track)
        db_session.flush()
        path = tmp_path / f"{track.id}.{suffix}"
        sf.write(path, np.zeros((4410, 2)), 44100, subtype="PCM_24")
        media = archive.store(
            db_session,
            track.id,
            user.id,
            "master",
            io.BytesIO(path.read_bytes()),
            path.name,
        )
        media.technical = {k: v for k, v in media.technical.items() if k != "bit_depth"}
        db_session.commit()
        return media

    return make


@pytest.mark.parametrize("suffix", ["wav", "flac", "aiff"])
def test_preview_then_apply_is_sample_exact_and_idempotent(
    db_session, legacy, suffix, caplog
):
    caplog.set_level("INFO", logger="sonarpush.audit")
    media = legacy(suffix)
    path = archive.media_path(media)
    original, digest, technical = path.read_bytes(), media.sha256, dict(media.technical)
    preview = loudness.backfill_bit_depth(db_session)
    assert preview == [
        {
            "media_id": media.id,
            "track_id": media.track_id,
            "status": "would_update",
            "bit_depth": 24,
        }
    ]
    assert media.technical == technical
    assert loudness.backfill_bit_depth(db_session, apply=True)[0]["status"] == "updated"
    db_session.commit()
    assert media.technical == {**technical, "bit_depth": 24}
    assert path.read_bytes() == original and media.sha256 == digest
    assert loudness.backfill_bit_depth(db_session, apply=True) == []
    # Evento di routine: va nel log dell'app, non nel database (SIP-0087).
    events = db_session.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.kind == "archive.bit_depth_recovered")
    )
    assert events == 0
    assert caplog.text.count("kind=archive.bit_depth_recovered") == 1


def test_existing_depth_and_other_tracks_are_untouched(db_session, legacy):
    first, second = legacy(), legacy()
    assert (
        loudness.backfill_bit_depth(db_session, apply=True, track_id=first.track_id)[0][
            "media_id"
        ]
        == first.id
    )
    db_session.commit()
    assert "bit_depth" not in second.technical
    second.technical = {**second.technical, "bit_depth": 16}
    db_session.commit()
    assert loudness.backfill_bit_depth(db_session, apply=True) == []
    assert second.technical["bit_depth"] == 16


def test_missing_corrupt_and_timed_out_files_do_not_block_others(
    db_session, legacy, monkeypatch
):
    missing, corrupt, timed, good = [legacy() for _ in range(4)]
    archive.media_path(missing).unlink()
    archive.media_path(corrupt).write_bytes(b"broken")
    timed_path = archive.media_path(timed)
    original = archive.probe_bit_depth

    def probe(path):
        if path == timed_path:
            raise subprocess.TimeoutExpired("ffprobe", 60)
        return original(path)

    monkeypatch.setattr(archive, "probe_bit_depth", probe)
    report = loudness.backfill_bit_depth(db_session, apply=True)
    assert [x["status"] for x in report] == [
        "unavailable_or_unreadable",
        "unavailable_or_unreadable",
        "unavailable_or_unreadable",
        "updated",
    ]
    assert good.technical["bit_depth"] == 24
    assert all("bit_depth" not in m.technical for m in (missing, corrupt, timed))


def test_concurrent_metadata_update_is_not_overwritten(db_session, legacy, monkeypatch):
    media = legacy()
    original = archive.probe_bit_depth

    def probe(path):
        result = original(path)
        media.technical = {**media.technical, "bit_depth": 16}
        db_session.flush()
        return result

    monkeypatch.setattr(archive, "probe_bit_depth", probe)
    assert loudness.backfill_bit_depth(db_session, apply=True)[0]["status"] == (
        "changed_during_probe"
    )
    assert media.technical["bit_depth"] == 16


def test_unknown_or_lossy_depth_is_not_invented(db_session, legacy, monkeypatch):
    media = legacy()
    monkeypatch.setattr(archive, "probe_bit_depth", lambda path: None)
    assert loudness.backfill_bit_depth(db_session, apply=True)[0]["status"] == "unknown"
    assert "bit_depth" not in media.technical
    assert (
        archive.audio_bit_depth({"bits_per_sample": 0, "bits_per_raw_sample": "24"}) == 24
    )
    assert archive.audio_bit_depth({"bits_per_sample": "invalid"}) is None


def test_cli_defaults_to_preview_and_requires_explicit_apply(
    db_session, legacy, monkeypatch, capsys, logged_client
):
    from scripts import backfill_audio_metadata as cli

    media = legacy()

    @contextmanager
    def session():
        yield db_session

    monkeypatch.setattr(cli, "SessionLocal", session)
    monkeypatch.setattr("sys.argv", ["backfill_audio_metadata"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["applied"] is False
    assert "bit_depth" not in media.technical
    monkeypatch.setattr("sys.argv", ["backfill_audio_metadata", "--apply"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["media"][0]["status"] == "updated"
    html = logged_client.get(f"/brani/{media.track_id}").text
    assert "Risoluzione compatibile con il lossless" in html
    assert "non conferma la disponibilità lossless su Spotify" in html
    assert "Eleggibile per lossless" not in html


def test_lossy_probe_does_not_invent_pcm_depth(tmp_path):
    path = tmp_path / "lossy.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.1",
            str(path),
        ],
        check=True,
    )
    assert archive.probe_bit_depth(path) is None


@pytest.mark.parametrize("rate", [44100, 48000])
def test_native_16bit_is_not_reclassified_as_below_threshold(rate):
    media = TrackMedia(
        content_type="audio/wav",
        technical={"codec": "pcm_s16le", "bit_depth": 16, "sample_rate": rate},
    )
    assert loudness.lossless_eligibility(media)["status"] == "eleggibile"
    assert not loudness.container_remaster_eligible(media)
