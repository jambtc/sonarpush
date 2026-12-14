"""Provenance, temporary WAV export and HTTP protection for SIP-0071."""

import io
from datetime import timedelta
from urllib.parse import unquote

import numpy as np
import pytest
import soundfile as sf
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import Asset, GenerationJob, Track
from app.services import generation as g
from app.services import stem_backing_jobs as backing
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def materials(db_session, user, tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    track = Track(title="Base prova", catalog={})
    db_session.add(track)
    db_session.flush()
    samples = np.tile(np.sin(np.arange(88200) * 0.05)[:, None] * 0.5, (1, 2)).astype(
        "float32"
    )

    def store(role, data, source_id=None):
        stream = io.BytesIO()
        sf.write(stream, data, 44100, format="WAV", subtype="FLOAT")
        stream.seek(0)
        return archive.store(
            db_session,
            track.id,
            user.id,
            role,
            stream,
            role + ".wav",
            source_media_id=source_id,
        )

    source = store("master", samples)
    stem = store("stem", samples * 0.4, source.id)
    stem.stem_role = "piano"
    campaign = g.material_campaign(db_session, track.id)
    run = GenerationJob(
        campaign_id=campaign.id,
        source_media_id=source.id,
        kind="stems",
        key=g.digest(["fixture", source.id]),
        state="succeeded",
        payload={
            "source_sha256": source.sha256,
            "amplitude_contract": backing.CONTRACT,
            "output_media_ids": {"piano": stem.id},
        },
    )
    db_session.add(run)
    db_session.commit()
    return track, source, stem, run, samples


def test_backing_dedupes_and_regenerates_expired_copy(db_session, user, materials):
    track, source, stem, run, _ = materials
    first = backing.enqueue(db_session, track.id, run.id, "piano", user.id)
    db_session.commit()
    assert backing.enqueue(db_session, track.id, run.id, "piano", user.id).id == first.id
    keyboard = backing.enqueue(db_session, track.id, run.id, "piano", user.id, 16)
    assert keyboard.id != first.id
    assert (
        backing.enqueue(db_session, track.id, run.id, "piano", user.id, 16).id
        == keyboard.id
    )
    with pytest.raises(backing.BackingError):
        backing.enqueue(db_session, track.id, run.id, "piano", user.id, 32)
    study = backing.enqueue(db_session, track.id, run.id, "piano", user.id, 16, 75)
    assert study.id != keyboard.id
    assert (
        backing.enqueue(db_session, track.id, run.id, "piano", user.id, 16, 75).id
        == study.id
    )
    with pytest.raises(backing.BackingError):
        backing.enqueue(db_session, track.id, run.id, "piano", user.id, 16, 50)
    first.state = "succeeded"
    db_session.commit()
    regenerated = backing.enqueue(db_session, track.id, run.id, "piano", user.id)
    assert regenerated.id != first.id
    assert regenerated.attempt == 2


@pytest.mark.parametrize(
    "problem",
    [
        "legacy",
        "other-track",
        "missing-target",
        "wrong-source",
        "changed-source",
        "removed-stem",
    ],
)
def test_invalid_provenance_rejected(db_session, user, materials, problem):
    track, source, stem, run, _ = materials
    target = "piano"
    track_id = track.id
    if problem == "legacy":
        run.payload = {**run.payload, "amplitude_contract": None}
    elif problem == "other-track":
        other = Track(title="Altro", catalog={})
        db_session.add(other)
        db_session.flush()
        track_id = other.id
    elif problem == "missing-target":
        target = "guitar"
    elif problem == "wrong-source":
        stem.source_media_id = None
    elif problem == "changed-source":
        source.sha256 = "0" * 64
    else:
        stem.deleted_at = g.now()
    db_session.flush()
    with pytest.raises(backing.BackingError):
        backing.enqueue(db_session, track_id, run.id, target, user.id)


def test_http_protects_backing_and_renders_legacy_explanation(
    logged_client, db_session, user, materials, monkeypatch
):
    track, source, stem, run, _ = materials
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    url = f"/api/catalog/tracks/{track.id}/stem-backing"
    body = {"run_id": run.id, "target": "piano"}
    assert logged_client.post(url, json=body).status_code == 400
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    assert (
        logged_client.post(
            url, json={**body, "target": "sax"}, headers=headers
        ).status_code
        == 422
    )
    assert (
        logged_client.post(url, json={**body, "bits": 32}, headers=headers).status_code
        == 422
    )
    assert (
        logged_client.post(
            url, json={**body, "speed_percent": 50}, headers=headers
        ).status_code
        == 422
    )
    response = logged_client.post(url, json=body, headers=headers)
    assert response.status_code == 200
    panel = (
        logged_client.get(f"/brani/{track.id}")
        .text.split('id="audio-stem"')[1]
        .split('id="audio-midi"')[0]
    )
    assert f'data-generation-job="{response.json()["id"]}"' in panel
    assert "data-backing-target" in panel and "data-job-progress-bar" in panel
    run.payload = {**run.payload, "amplitude_contract": None}
    db_session.commit()
    assert logged_client.post(url, json=body, headers=headers).status_code == 409
    page = logged_client.get(f"/brani/{track.id}").text
    assert "le precedenti non garantiscono la scala originale" in page


def test_http_requires_login(client, materials):
    track, source, stem, run, _ = materials
    response = client.post(
        f"/api/catalog/tracks/{track.id}/stem-backing",
        json={"run_id": run.id, "target": "piano"},
        follow_redirects=False,
    )
    assert response.status_code in (401, 303)


@pytest.mark.parametrize("speed", [75, 100])
@pytest.mark.parametrize("bits", [16, 24])
def test_job_writes_correct_residual_without_touching_source(
    db_session, db_engine, user, materials, logged_client, bits, speed
):
    track, source, stem, run, samples = materials
    job = backing.enqueue(db_session, track.id, run.id, "piano", user.id, bits, speed)
    job_id = job.id
    original = archive.media_path(source).read_bytes()
    db_session.commit()
    # Use the test transaction connection, so the worker sees fixture rows.
    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    from app.services.generation_runner import execute

    execute(factory, job_id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job_id)
    assert job.state == "succeeded", job.error
    asset = db_session.get(Asset, job.output_id)
    actual, rate = sf.read(asset.storage_path, always_2d=True)
    if speed == 100:
        np.testing.assert_allclose(
            actual, samples * 0.6, atol=7e-5 if bits == 16 else 2e-7
        )
    else:
        assert abs(len(actual) / rate - len(samples) / rate / 0.75) < 0.1

        def peak(data):
            return np.argmax(np.abs(np.fft.rfft(data[:, 0]))) * rate / len(data)

        assert abs(peak(actual) - peak(samples)) < 2
        assert "studio-75pct" in asset.original_filename
    assert rate == 44100 and sf.info(asset.storage_path).subtype == f"PCM_{bits}"
    if bits == 16:
        with open(asset.storage_path, "rb") as handle:
            header = handle.read(36)
        assert header[8:16] == b"WAVEfmt " and header[20:22] == b"\x01\x00"
    assert "Base prova-senza-pianoforte" in asset.original_filename
    assert timedelta(hours=23) < asset.expires_at - g.now() <= timedelta(hours=24)
    assert archive.media_path(source).read_bytes() == original
    assert job.payload["progress_percent"] == 100
    preview = logged_client.get(
        f"/api/assets/{asset.id}/preview", headers={"Range": "bytes=0-43"}
    )
    assert preview.status_code == 206
    assert preview.content[:4] == b"RIFF"
    download = logged_client.get(f"/api/assets/{asset.id}/export")
    assert download.status_code == 200
    assert asset.original_filename in unquote(download.headers["content-disposition"])
