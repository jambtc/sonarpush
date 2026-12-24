"""SIP-0043: analisi al caricamento, origine dichiarata, tre sezioni."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import GenerationJob, Track, TrackMedia
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


@pytest.fixture
def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 44100)
    return out.getvalue()


@pytest.fixture
def track(db_session):
    row = Track(title="Brano audio", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def _upload(client, track_id, wav_bytes, name="m.wav", role="master"):
    return client.post(
        f"/api/catalog/tracks/{track_id}/media",
        headers=headers(client),
        data={"role": role},
        files={"file": (name, wav_bytes, "audio/wav")},
    )


# ── analisi al caricamento ──────────────────────────────────────────────────


def test_uploading_a_master_queues_its_measurement(
    logged_client, db_session, track, archive_env, wav_bytes
):
    """Il loudness si misura da solo: era l'unico modo di ottenerlo a mano."""
    assert _upload(logged_client, track.id, wav_bytes).status_code == 200
    db_session.expire_all()
    jobs = db_session.query(GenerationJob).filter_by(kind="loudness").all()
    assert len(jobs) == 1
    assert jobs[0].state in ("queued", "running", "succeeded")
    assert db_session.query(GenerationJob).filter_by(kind="music_analysis").count() == 0


def test_each_version_gets_its_own_measure(
    logged_client, db_session, track, archive_env, wav_bytes
):
    """Due caricamenti sono due versioni, e ognuna ha la propria misura.

    L'idempotenza vale sulla singola versione, non sul contenuto: la misura e'
    indicizzata per versione, e due righe d'archivio distinte devono poter
    mostrare ciascuna il proprio numero.
    """
    _upload(logged_client, track.id, wav_bytes)
    _upload(logged_client, track.id, wav_bytes, name="uguale.wav")
    db_session.expire_all()
    assert db_session.query(GenerationJob).filter_by(kind="loudness").count() == 2


def test_the_same_version_is_not_measured_twice(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    from app.services import loudness

    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()
    first = loudness.enqueue_analysis(db_session, media, user.id)
    db_session.commit()
    assert loudness.enqueue_analysis(db_session, media, user.id).id == first.id


def test_only_masters_are_measured(
    logged_client, db_session, track, archive_env, wav_bytes, tmp_path
):
    import subprocess

    cover = tmp_path / "c.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=1000x1000",
            "-frames:v",
            "1",
            str(cover),
        ],
        check=True,
    )
    _upload(logged_client, track.id, cover.read_bytes(), "c.jpg", role="cover")
    db_session.expire_all()
    assert db_session.query(GenerationJob).filter_by(kind="loudness").count() == 0


def test_a_failed_queue_does_not_fail_the_upload(
    logged_client, db_session, track, archive_env, wav_bytes, monkeypatch
):
    """Il file e' gia' salvato: una misura non partita non e' un errore."""
    from app.services import loudness

    def boom(*args, **kwargs):
        raise RuntimeError("coda non disponibile")

    monkeypatch.setattr(loudness, "enqueue_analysis", boom)
    response = _upload(logged_client, track.id, wav_bytes)
    assert response.status_code == 200
    db_session.expire_all()
    stored = db_session.query(TrackMedia).filter_by(track_id=track.id).all()
    assert len(stored) == 1 and archive.available(stored[0])


# ── origine delle versioni ──────────────────────────────────────────────────


def test_an_uploaded_version_declares_no_production_origin(
    logged_client, track, archive_env, wav_bytes
):
    _upload(logged_client, track.id, wav_bytes)
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    row = next(m for m in detail["media"] if m["role"] == "master")
    assert row["origin"] is None


def test_a_produced_version_declares_what_made_it_and_from_where(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    from app.services import generation as g

    source = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "v1.wav"
    )
    derived = archive.store(
        db_session,
        track.id,
        user.id,
        "master",
        io.BytesIO(wav_bytes + b"\x00\x00"),
        "v2.wav",
        source_media_id=source.id,
    )
    db_session.add(
        GenerationJob(
            campaign_id=g.material_campaign(db_session, track.id).id,
            source_media_id=source.id,
            output_media_id=derived.id,
            kind="eq_master",
            key="origine-test",
            attempt=1,
            state="succeeded",
            payload={},
        )
    )
    db_session.commit()

    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    row = next(m for m in detail["media"] if m["id"] == derived.id)
    assert row["origin"]["kind"] == "eq_master"
    assert row["origin"]["label"] == "Equalizzata e normalizzata"
    assert row["origin"]["source_version"] == source.version


# ── tre sezioni ─────────────────────────────────────────────────────────────


def test_audio_upload_and_master_share_one_workspace(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    archive.store(db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav")
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    for section in (
        'id="audio-file"',
        'id="audio-master"',
        'id="audio-stem"',
        'id="audio-mp3"',
        'id="audio-style"',
    ):
        assert section in page, section
    assert "File in lavorazione" in page
    assert "Masterizzazione" in page
    # Due tab sotto il file in lavorazione: prima si legge, poi si lavora.
    assert 'data-section-index="audio-work"' in page
    assert page.index('id="media-form"') < page.index('data-section-index="audio-work"')
    assert page.index('class="studio-technical"') < page.index('id="audio-master"')
    assert (
        '<section id="audio-file" aria-label="File in lavorazione" class="panel-section"'
        ' data-section-of="audio-work" role="tabpanel">' in page
    )
    assert (
        '<section id="audio-master" aria-label="Masterizzazione" class="panel-section"'
        ' data-section-of="audio-work" role="tabpanel" hidden>' in page
    )
    # I materiali hanno un indice proprio (SIP-0081): la prima e' lo stem.
    assert (
        '<section class="panel-section" data-section-of="materiali" id="audio-stem"'
        ' role="tabpanel">' in page
    )
    for hidden in ("audio-mp3", "audio-style"):
        assert (
            f'<section class="panel-section" data-section-of="materiali" id="{hidden}"'
            ' role="tabpanel" hidden>' in page
        ), hidden


def test_the_mp3_copy_has_its_own_section(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """I tag occupavano quanto la scheda tecnica del file sopra di loro."""
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    archive.select_master(db_session, media, user.id)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    mp3_section = page.split('id="audio-mp3"', 1)[1].split('id="copertina"', 1)[0]
    assert "data-mp3-export" in mp3_section
    assert "data-mp3-generate" in mp3_section
    assert 'aria-label="Genera MP3"' in mp3_section
    assert "I campi vuoti restano fuori" not in mp3_section
    assert "<svg" in mp3_section.split('class="mp3-actions"', 1)[1].split("</div>", 1)[0]
    file_section = page.split('id="audio-file"', 1)[1].split('id="audio-master"', 1)[0]
    assert "data-mp3-export" not in file_section


def test_large_audio_and_video_uploads_show_real_progress(logged_client, track):
    page = logged_client.get(f"/brani/{track.id}").text
    audio_form = page.split('id="media-form"', 1)[1].split("</form>", 1)[0]
    video_form = page.split('id="video-upload-form"', 1)[1].split("</form>", 1)[0]
    assert "data-upload-progress" in audio_form
    assert "Avanzamento caricamento audio" in audio_form
    assert "data-upload-progress" in video_form
    assert "Avanzamento caricamento video o Canvas" in video_form

    script = Path("app/static/catalog.js").read_text()
    assert "request.upload.addEventListener('progress'" in script
    assert "Upload completato. Verifica del file in corso" in script


def test_mp3_generation_and_completion_keep_the_mp3_section_open():
    script = Path("app/static/catalog.js").read_text()
    assert "history.replaceState(null, '', '#audio-mp3')" in script
    assert "`#${button.dataset.section}`" in script
    assert "window.sonarpushConfirm('Nessuna copertina" in script
    assert "collection_id: kind === 'collection'" in script


def test_without_an_active_master_the_mp3_section_says_where_to_pick_one(
    logged_client, track, archive_env
):
    page = logged_client.get(f"/brani/{track.id}").text
    mp3_section = page.split('id="audio-mp3"', 1)[1].split('id="copertina"', 1)[0]
    assert "data-mp3-generate" not in mp3_section
    assert "Serve un master attivo" in mp3_section


# ── la misura non si chiede (SIP-0048) ──────────────────────────────────────


def test_a_measurement_in_progress_is_declared_not_requested(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Partiva da sola dal 2026-09-19, e la scheda chiedeva di avviarla."""
    from app.services import loudness

    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    archive.select_master(db_session, media, user.id)
    loudness.enqueue_analysis(db_session, media, user.id)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Misura del loudness in corso" in page
    assert "data-loudness-progress" in page
    assert ">Analizza<" not in page


def test_without_a_queued_measurement_the_command_comes_back(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Se la coda non accetta il lavoro serve un modo per chiederla."""
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    archive.select_master(db_session, media, user.id)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Misura ora" in page
    assert "Misura del loudness in corso" not in page


def test_materials_have_their_own_tab_after_video(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Stem, MIDI, MP3, tastiere e style escono dall'audio (SIP-0081).

    Stavano nell'indice dell'audio alla pari della catena che porta al master:
    una riga che diceva "vengono dopo" non separava niente.
    """
    archive.store(db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav")
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    # Materials follow video on desktop and mobile.
    assert (
        page.index('data-tab="file"')
        < page.index('data-tab="video"')
        < page.index('data-tab="materiali"')
    )
    assert (
        page.index('data-mobile-tab="file"')
        < page.index('data-mobile-tab="video"')
        < page.index('data-mobile-tab="materiali"')
    )
    audio_index = page.split('id="file"', 1)[1].split('id="materiali"', 1)[0]
    for gone in (
        "audio-stem",
        "audio-midi",
        "audio-mp3",
        "audio-keyboards",
        "audio-style",
    ):
        assert f'data-section="{gone}"' not in audio_index, gone
    # L'eliminazione resta in Audio: elimina anche originali e master.
    assert 'id="audio-delete"' in audio_index
    materials = page.split('<section id="materiali"', 1)[1].split(
        '<section id="copertina"', 1
    )[0]
    # Le ancore restano le stesse: dopo un'azione la pagina ricarica su di
    # loro, e un'ancora apre il tab che la contiene, qualunque sia.
    for kept in (
        "audio-stem",
        "audio-midi",
        "audio-mp3",
        "audio-keyboards",
        "audio-style",
    ):
        assert f'id="{kept}"' in materials, kept
        assert f'data-section="{kept}"' in materials, kept
    assert "Materiali" in materials
    assert "Mostra analisi tecnica" not in page
    assert "Altre versioni" not in page
    assert "Normalizzazione e altre elaborazioni" not in page
