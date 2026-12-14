"""Masterizzazione di riferimento: il riferimento non sopravvive al job (SIP-0025)."""

import io
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import mastering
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
    monkeypatch.setattr(settings, "sp_mastering_enabled", True)
    return settings


@pytest.fixture
def disabled(monkeypatch):
    """Forza il flag a spento: non fidarsi del default di `.env`, che
    l'operatore puo' aver attivato davvero su questa istanza.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_mastering_enabled", False)
    return settings


@pytest.fixture
def track(db_session):
    track = Track(title="Brano da masterizzare", catalog={})
    db_session.add(track)
    db_session.commit()
    return track


def _wav_bytes(path, freq, seconds=3):
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
            "-i", f"sine=frequency={freq}:duration={seconds}",
            "-ar", "44100", "-ac", "2", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def master_bytes(archive_env):
    return _wav_bytes(archive_env / "target.wav", 440)


@pytest.fixture
def reference_bytes(archive_env):
    return _wav_bytes(archive_env / "reference.wav", 220)


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_enqueue_requires_flag_and_master_role(
    db_session, user, track, archive_env, master_bytes, reference_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    with pytest.raises(mastering.MasteringError, match="abilitata"):
        mastering.enqueue(
            db_session, media, user.id, io.BytesIO(reference_bytes), "ref.wav"
        )


def test_enqueue_rejects_reference_over_size_limit_and_leaves_no_residue(
    db_session, user, track, archive_env, master_bytes, enabled, monkeypatch
):
    monkeypatch.setattr(enabled, "sp_mastering_reference_max_mb", 1)
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    from app.services import vault

    before = list(vault.vault_root().glob("*"))
    huge = b"\x00" * (2 * 1024 * 1024)
    with pytest.raises(mastering.MasteringError, match="MB"):
        mastering.enqueue(db_session, media, user.id, io.BytesIO(huge), "ref.wav")
    after = list(vault.vault_root().glob("*"))
    assert before == after


def test_enqueue_rejects_non_audio_reference(
    db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    with pytest.raises(mastering.MasteringError, match="non valido"):
        mastering.enqueue(db_session, media, user.id, io.BytesIO(b"not audio"), "ref.wav")


def test_execute_masters_against_reference_and_keeps_original(
    db_engine, archive_env, master_bytes, reference_bytes, enabled
):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="mastering-worker@example.test", password_hash="unused")
        track = Track(title="Mastering worker", catalog={})
        session.add_all([account, track])
        session.flush()
        source = archive.store(
            session, track.id, account.id, "master", io.BytesIO(master_bytes), "m.wav"
        )
        job = mastering.enqueue(
            session, source, account.id, io.BytesIO(reference_bytes), "ref.wav"
        )
        session.commit()
        job_id, source_id = job.id, source.id
        reference_path = job.payload["reference_vault_path"]
    assert Path(reference_path).is_file()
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
            # Il mastering precede la normalizzazione (SIP-0024): l'output non
            # è solo un file mastered, è già entro il profilo Spotify.
            from app.services import loudness

            analysis = loudness.analysis_for(session, output)
            assert analysis is not None
            assert analysis.loudness_status == "in_linea"
        # Il riferimento non deve sopravvivere al job, a prescindere dall'esito.
        assert not Path(reference_path).is_file()
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_dossier_shows_mastering_form_only_when_enabled(
    logged_client, db_session, user, track, archive_env, master_bytes, enabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()

    on = logged_client.get(f"/brani/{track.id}")
    assert "Crea versione masterizzata" in on.text
    assert f'data-mastering-media="{media.id}"' in on.text


def test_dossier_hides_mastering_form_when_disabled(
    logged_client, db_session, user, track, archive_env, master_bytes, disabled
):
    archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()

    off = logged_client.get(f"/brani/{track.id}")
    assert "Crea versione masterizzata" not in off.text


def test_http_endpoint_requires_csrf_and_respects_flag(
    logged_client, db_session, user, track, archive_env, master_bytes, disabled
):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    db_session.commit()

    off = logged_client.post(
        f"/api/catalog/media/{media.id}/master",
        files={"reference": ("ref.wav", io.BytesIO(master_bytes), "audio/wav")},
        headers=headers(logged_client),
    )
    assert off.status_code == 409

    no_csrf = logged_client.post(
        f"/api/catalog/media/{media.id}/master",
        files={"reference": ("ref.wav", io.BytesIO(master_bytes), "audio/wav")},
    )
    assert no_csrf.status_code == 400


# ── comandi diretti (SIP-0048) ──────────────────────────────────────────────


def test_the_improvements_are_not_behind_a_menu(
    logged_client, db_session, user, track, archive_env, master_bytes, monkeypatch
):
    """Il menu conteneva spesso una voce sola: due passaggi per un comando."""
    monkeypatch.setattr(get_settings(), "sp_mastering_enabled", True)
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(master_bytes), "m.wav"
    )
    archive.select_master(db_session, media, user.id)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Tipo di intervento" not in page
    assert "Migliora questo master" not in page
    assert "data-improve-select" not in page
    # I comandi restano, e non sono nascosti.
    assert "data-mastering-form" in page
    assert "improve-panel" in page
    assert "hidden" not in page.split('class="improve-panel"', 1)[1].split(">", 1)[0]
