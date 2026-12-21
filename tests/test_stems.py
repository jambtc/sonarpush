"""Separazione stem locale su CPU via Demucs (SIP-0028)."""

import hashlib
import io
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import music_analysis, stems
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
    monkeypatch.setattr(settings, "sp_stems_enabled", True)
    return settings


@pytest.fixture
def disabled(monkeypatch):
    """Forza il flag a spento: non fidarsi del default di `.env`, che
    l'operatore puo' aver attivato davvero su questa istanza.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_stems_enabled", False)
    return settings


@pytest.fixture
def track(db_session):
    track = Track(title="Brano da separare in stem", catalog={})
    db_session.add(track)
    db_session.commit()
    return track


@pytest.fixture
def master_bytes(archive_env):
    path = archive_env / "master.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6",
            "-filter_complex",
            "amix=inputs=2",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_model_download_is_pinned_and_tampering_is_rejected(archive_env, monkeypatch):
    payload = b"pesi-demucs-test"
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_stems_model_path", str(archive_env / "models"))
    monkeypatch.setattr(stems, "MODEL_FILENAME", "model-test.th")
    monkeypatch.setattr(stems, "MODEL_SIZE", len(payload))
    monkeypatch.setattr(stems, "MODEL_SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(stems, "urlopen", lambda *_args, **_kwargs: io.BytesIO(payload))

    path = stems.prepare_model()
    assert path.read_bytes() == payload
    assert stems.verify_model() == path
    path.write_bytes(b"pesi-manomessi")
    with pytest.raises(stems.StemsError, match="dimensione non valida"):
        stems.verify_model()


def test_enqueue_requires_flag_and_master_role(
    db_session, user, track, archive_env, master_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    with pytest.raises(stems.StemsError, match="abilitata"):
        stems.enqueue(db_session, media, user.id)


def test_enqueue_rejects_non_master_role(db_session, user, track, archive_env, enabled):
    path = archive_env / "photo.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=400x400",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(path.read_bytes()), "p.jpg"
    )
    with pytest.raises(stems.StemsError, match="master disponibile"):
        stems.enqueue(db_session, photo, user.id)


@pytest.mark.parametrize(
    "quality,shifts,overlap", [("standard", "1", "0.25"), ("accurate", "4", "0.5")]
)
def test_execute_produces_six_stems_and_keeps_master_intact(
    db_engine, archive_env, master_bytes, enabled, monkeypatch, quality, shifts, overlap
):
    # Il test verifica orchestrazione, archivio e integrita' del master. Il
    # modello reale pesa decine di MB e viene verificato dall'entrypoint del
    # worker; scaricarlo nella CI renderebbe questo test dipendente dalla rete.
    monkeypatch.setattr(stems, "verify_model", lambda: archive_env / "model.th")
    monkeypatch.setattr(enabled, "sp_music_analysis_enabled", True)
    monkeypatch.setattr(enabled, "sp_music_analysis_deep_enabled", True)
    real_process_run = stems.process.run

    def fake_demucs(command, **_kwargs):
        if command[0] != "demucs":
            return real_process_run(command, **_kwargs)
        assert "--float32" in command
        assert command[command.index("--clip-mode") + 1] == "none"
        assert command[command.index("--shifts") + 1] == shifts
        assert command[command.index("--overlap") + 1] == overlap
        assert _kwargs["timeout"] == get_settings().sp_stems_timeout_sec * (
            6 if quality == "accurate" else 1
        )
        output_root = Path(command[command.index("-o") + 1])
        source = Path(command[-1])
        produced = output_root / stems.MODEL / source.stem
        produced.mkdir(parents=True)
        for name in stems.STEM_NAMES:
            (produced / f"{name}.wav").write_bytes(source.read_bytes())
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(stems.process, "run", fake_demucs)
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="stems-worker@example.test", password_hash="unused")
        track = Track(title="Stems worker", catalog={})
        session.add_all([account, track])
        session.flush()
        source = archive.store(
            session, track.id, account.id, "master", io.BytesIO(master_bytes), "m.wav"
        )
        job = stems.enqueue(session, source, account.id, quality=quality)
        session.commit()
        job_id, source_id, track_id = job.id, source.id, track.id
    try:
        from app.services.generation_runner import execute

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            assert job.payload["progress_percent"] == 100
            source = session.get(TrackMedia, source_id)
            assert archive.media_path(source).read_bytes() == master_bytes

            ids = job.payload["output_media_ids"]
            assert set(ids.keys()) == set(stems.STEM_NAMES)
            stem_rows = list(
                session.query(TrackMedia).filter_by(track_id=track_id, role="stem")
            )
            assert len(stem_rows) == 6
            roles = {row.stem_role for row in stem_rows}
            # Chitarra e pianoforte escono da "altro" e diventano sorgenti
            # proprie: e' il motivo per cui il modello e' cambiato (SIP-0040).
            assert {"guitar", "piano"} <= roles
            assert "other" in roles
            for row in stem_rows:
                assert row.stem_role in stems.STEM_NAMES
                assert row.source_media_id == source.id
                assert archive.available(row)

            measured = job.payload["instrumentation"]
            assert set(measured["relative_levels_db"]) == set(stems.STEM_NAMES)
            assert measured["detected"]
            assert session.get(Track, track_id).music_style_analysis is None
            profile = music_analysis._from_stems(session, source, instrumental=True)
            assert profile["stem_run_id"] == job.id
            assert "vocals" not in {item["role"] for item in profile["detected"]}

            # Existing separations without measurements use the archived WAVs.
            original = job.payload
            job.payload = {k: v for k, v in original.items() if k != "instrumentation"}
            session.flush()
            assert music_analysis._from_stems(session, source, True) == profile

            for field, value in (("source_sha256", "other"), ("amplitude_contract", "")):
                job.payload = {**original, field: value}
                session.flush()
                assert music_analysis._from_stems(session, source, True) is None
            job.payload = original
            stem_rows[0].source_media_id = None
            session.flush()
            assert music_analysis._from_stems(session, source, True) is None
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_enqueue_dedupes_active_job(
    db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    first = stems.enqueue(db_session, media, user.id)
    db_session.commit()
    again = stems.enqueue(db_session, media, user.id)
    assert again.id == first.id


def test_http_endpoint_requires_csrf_and_respects_flag(
    logged_client, db_session, user, track, archive_env, master_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()

    off = logged_client.post(
        f"/api/catalog/media/{media.id}/stems", headers=headers(logged_client)
    )
    assert off.status_code == 409

    no_csrf = logged_client.post(f"/api/catalog/media/{media.id}/stems")
    assert no_csrf.status_code == 400


def test_regeneration_is_idempotent_and_profiles_are_distinct(
    db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    first = stems.enqueue(db_session, media, user.id)
    first.state = "succeeded"
    first.payload = {**first.payload, "output_media_ids": {"vocals": media.id}}
    db_session.commit()
    assert stems.enqueue(db_session, media, user.id).id == first.id
    second = stems.enqueue(db_session, media, user.id, regenerate_after=first.id)
    db_session.commit()
    assert second.id != first.id
    assert (
        stems.enqueue(db_session, media, user.id, regenerate_after=first.id).id
        == second.id
    )
    # Different profiles cannot overlap on the same audio source.
    assert stems.enqueue(db_session, media, user.id, quality="accurate").id == second.id
    second.state = "succeeded"
    second.payload = {**second.payload, "output_media_ids": {"vocals": media.id}}
    db_session.commit()
    # A delayed duplicate from another tab must not regenerate again.
    assert (
        stems.enqueue(db_session, media, user.id, regenerate_after=first.id).id
        == second.id
    )
    accurate = stems.enqueue(db_session, media, user.id, quality="accurate")
    assert accurate.id != second.id
    assert accurate.payload["shifts"] == 4
    assert accurate.payload["overlap"] == 0.5


def test_http_rejects_invalid_stem_profile(
    logged_client, db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()
    response = logged_client.post(
        f"/api/catalog/media/{media.id}/stems",
        json={"quality": "arbitrary"},
        headers=headers(logged_client),
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "state,progress", [("queued", 0), ("running", 37), ("cancel_requested", 37)]
)
def test_original_upload_shows_stem_progress_inside_section(
    logged_client,
    db_session,
    user,
    track,
    archive_env,
    master_bytes,
    enabled,
    state,
    progress,
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "original.wav"
    )
    job = stems.enqueue(db_session, media, user.id, quality="accurate")
    job.state = state
    job.phase = "Separazione stem in corso"
    job.payload = {**job.payload, "progress_percent": progress}
    db_session.commit()
    response = logged_client.get(f"/brani/{track.id}#audio-stem")
    assert response.status_code == 200
    panel = response.text.split('id="audio-stem"')[1].split('id="audio-midi"')[0]
    assert f'data-generation-job="{job.id}"' in panel
    assert f'aria-valuenow="{progress}"' in panel
    assert "data-job-timer" in panel
    assert f'data-stems="{media.id}" class="disabled" disabled' in panel
    assert "Separazione in corso" in panel
    assert "data-stems-start hidden" in panel
