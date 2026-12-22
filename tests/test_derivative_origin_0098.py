"""SIP-0098: every material says which master it was made from."""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.models import Asset, AssetKind, AssetState, GenerationJob, Track
from app.services import derivative_origin, stems
from app.services import generation as g
from app.services import track_archive as archive


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    monkeypatch.setattr(settings, "sp_stems_enabled", True)
    monkeypatch.setattr(settings, "sp_midi_enabled", True)
    return tmp_path


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 4410)
    return out.getvalue()


def _master(session, user, track, name):
    media = archive.store(session, track.id, user.id, "master", io.BytesIO(_wav()), name)
    track.selected_master_media_id = media.id
    session.commit()
    return media


def _mp3_copy(session, track, source_id, folder):
    path = folder / f"copia-{source_id}.mp3"
    path.write_bytes(b"\x00" * 32)
    asset = Asset(
        track_id=track.id,
        original_filename=path.name,
        content_type="audio/mpeg",
        size_bytes=32,
        sha256="z" * 64,
        kind=AssetKind.DERIVED,
        state=AssetState.UPLOADED,
        storage_path=str(path),
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    session.add(asset)
    session.flush()
    session.add(
        GenerationJob(
            campaign_id=g.material_campaign(session, track.id).id,
            source_media_id=source_id,
            kind="mp3_export",
            key=g.digest(["sip-0098", track.id, asset.id]),
            state="succeeded",
            payload={},
            output_id=asset.id,
        )
    )
    session.commit()


def _section(page: str, anchor: str) -> str:
    return page.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


@pytest.fixture
def track(db_session):
    row = Track(title="Origine", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def test_the_mp3_copy_names_its_master(
    logged_client, db_session, user, track, archive_env
):
    master = _master(db_session, user, track, "export-ampl.wav")
    _mp3_copy(db_session, track, master.id, archive_env)
    section = _section(logged_client.get(f"/brani/{track.id}").text, "audio-mp3")
    assert f'data-origin="{master.id}"' in section
    assert "export-ampl.wav" in section
    assert f"v{master.version}" in section
    assert "origin-stale" not in section


def test_a_new_active_master_turns_the_line_into_a_warning(
    logged_client, db_session, user, track, archive_env
):
    first = _master(db_session, user, track, "prima.wav")
    _mp3_copy(db_session, track, first.id, archive_env)
    _master(db_session, user, track, "seconda.wav")
    section = _section(logged_client.get(f"/brani/{track.id}").text, "audio-mp3")
    assert "origin-stale" in section
    assert "prima.wav" in section
    assert "master precedente" in section


def test_a_stem_run_names_its_master(logged_client, db_session, user, track, archive_env):
    master = _master(db_session, user, track, "per-stem.wav")
    job = stems.enqueue(db_session, master, user.id)
    vocals = archive.store(
        db_session, track.id, user.id, "stem", io.BytesIO(_wav()), "vocals.wav"
    )
    vocals.stem_role = "vocals"
    vocals.source_media_id = master.id
    job.state = "succeeded"
    job.payload = {**job.payload, "output_media_ids": {"vocals": vocals.id}}
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-origin="{master.id}"' in _section(page, "audio-stem")
    assert "per-stem.wav" in _section(page, "audio-midi")


def test_a_material_without_a_known_master_shows_nothing(
    logged_client, db_session, user, track, archive_env
):
    _master(db_session, user, track, "m.wav")
    _mp3_copy(db_session, track, None, archive_env)
    assert "data-origin" not in logged_client.get(f"/brani/{track.id}").text


def test_the_time_is_shown_in_the_app_time_zone(monkeypatch):
    monkeypatch.setattr(get_settings(), "tz", "Europe/Rome")
    assert derivative_origin.local_time("2026-12-22T17:40:00+00:00") == "22/12/2026 18:40"
    assert derivative_origin.local_time(None) == ""
    assert derivative_origin.local_time("non una data") == ""
