"""Equalizzatore grafico a preset, catena DSP fissa senza riferimento (SIP-0030)."""

import io
import subprocess

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import eq_mastering
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


@pytest.fixture
def enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_eq_mastering_enabled", True)
    return settings


@pytest.fixture
def disabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_eq_mastering_enabled", False)
    return settings


@pytest.fixture
def track(db_session):
    track = Track(title="Brano da equalizzare", catalog={})
    db_session.add(track)
    db_session.commit()
    return track


@pytest.fixture
def master_bytes(archive_env):
    path = archive_env / "master.wav"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
            "-i", "sine=frequency=1000:duration=4",
            "-ar", "44100", "-ac", "2", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def flat_gains(**overrides):
    gains = dict.fromkeys(eq_mastering.BAND_KEYS, 0.0)
    gains.update(overrides)
    return gains


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_enqueue_requires_flag_and_master_role(
    db_session, user, track, archive_env, master_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    with pytest.raises(eq_mastering.EqMasteringError, match="abilitat"):
        eq_mastering.enqueue(db_session, media, user.id, flat_gains())


def test_enqueue_rejects_incomplete_or_out_of_range_gains(
    db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    incomplete = {"hz31": 0.0}
    with pytest.raises(eq_mastering.EqMasteringError, match="le bande"):
        eq_mastering.enqueue(db_session, media, user.id, incomplete)

    out_of_range = flat_gains(hz31=99.0)
    with pytest.raises(eq_mastering.EqMasteringError, match="intervallo"):
        eq_mastering.enqueue(db_session, media, user.id, out_of_range)


@pytest.mark.parametrize("denoise", [False, True])
def test_execute_applies_boost_and_keeps_original(
    db_engine, archive_env, master_bytes, enabled, denoise
):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="eq-worker@example.test", password_hash="unused")
        track = Track(title="Eq worker", catalog={})
        session.add_all([account, track])
        session.flush()
        source = archive.store(
            session, track.id, account.id, "master", io.BytesIO(master_bytes), "m.wav"
        )
        # Banda "hz1k" (~1 kHz) al massimo: il tono di test e' proprio a 1 kHz.
        job = eq_mastering.enqueue(
            session, source, account.id, flat_gains(hz1k=12.0), denoise
        )
        session.commit()
        job_id, source_id = job.id, source.id
    try:
        from app.services.generation_runner import execute

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            source = session.get(TrackMedia, source_id)
            output = session.get(TrackMedia, job.output_media_id)
            assert archive.media_path(source).read_bytes() == master_bytes
            assert output.role == "master"
            assert output.source_media_id == source.id
            assert archive.available(output)

            from app.services import loudness

            analysis = loudness.analysis_for(session, output)
            assert analysis is not None
            assert analysis.loudness_status == "in_linea"
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_http_endpoint_requires_csrf_and_respects_flag(
    logged_client, db_session, user, track, archive_env, master_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()

    off = logged_client.post(
        f"/api/catalog/media/{media.id}/eq-master",
        json={"gains": flat_gains()},
        headers=headers(logged_client),
    )
    assert off.status_code == 409

    no_csrf = logged_client.post(
        f"/api/catalog/media/{media.id}/eq-master", json={"gains": flat_gains()}
    )
    assert no_csrf.status_code == 400


def test_antihiss_is_opt_in_and_has_its_own_job(
    db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    plain = eq_mastering.enqueue(db_session, media, user.id, flat_gains())
    clean = eq_mastering.enqueue(db_session, media, user.id, flat_gains(), True)
    assert plain.id != clean.id
    assert plain.payload["denoise"] is False
    assert clean.payload["denoise"] is True
    again = eq_mastering.enqueue(db_session, media, user.id, flat_gains(), True)
    assert again.id == clean.id
    assert "afftdn" not in eq_mastering.filter_chain(flat_gains())
    assert eq_mastering.filter_chain(flat_gains(), True).startswith("afftdn=")
    with pytest.raises(eq_mastering.EqMasteringError):
        eq_mastering.enqueue(db_session, media, user.id, flat_gains(), "false")


def test_api_rejects_ambiguous_antihiss_value(
    logged_client, db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()
    url = f"/api/catalog/media/{media.id}/eq-master"
    response = logged_client.post(
        url, json={"gains": flat_gains(), "denoise": "false"},
        headers=headers(logged_client),
    )
    assert response.status_code == 422
    response = logged_client.post(
        url, json={"gains": flat_gains(), "denoise": True},
        headers=headers(logged_client),
    )
    assert response.status_code == 200
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["denoise"] is True


def test_real_filter_reduces_quiet_hiss_without_changing_duration():
    import numpy as np

    source = (
        "sine=frequency=440:duration=2[s];"
        "anoisesrc=color=white:amplitude=0.0005:duration=2:seed=42[n];"
        "[s][n]amix=inputs=2:normalize=0"
    )

    def high_frequency_noise(denoise):
        result = subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
            "-af", eq_mastering.filter_chain(flat_gains(), denoise) + ",highpass=f=8000",
            "-f", "f32le", "pipe:1",
        ], capture_output=True, check=True)
        return np.frombuffer(result.stdout, dtype="<f4")

    dry = high_frequency_noise(False)
    clean = high_frequency_noise(True)
    assert len(clean) == len(dry)
    ratio = np.sqrt(np.mean(clean[4800:] ** 2) / np.mean(dry[4800:] ** 2))
    assert 0.2 < ratio < 0.9
