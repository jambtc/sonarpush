"""Experimental MIDI: real CPU inference plus private worker lifecycle."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import wave
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import Asset, GenerationJob, Track
from app.services import process, stem_midi
from app.services import track_archive as archive
from app.services.generation_runner import execute
from tests.conftest import _csrf_from


@pytest.fixture
def midi_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    monkeypatch.setattr(settings, "sp_midi_enabled", True)
    return tmp_path


def stem(session, user, role="piano", title="MIDI test"):
    track = Track(title=title, catalog={})
    session.add(track)
    session.flush()
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(22050)
        audio.writeframes(b"\x00\x00" * 22050 * 2)
    media = archive.store(
        session, track.id, user.id, "stem", io.BytesIO(out.getvalue()), "source.wav"
    )
    media.stem_role = role
    session.commit()
    return media


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_auth_and_csrf(client, logged_client, db_session, user, midi_env):
    media = stem(db_session, user)
    # logged_client is authenticated: missing CSRF must still fail.
    response = logged_client.post(f"/api/catalog/media/{media.id}/midi", json={})
    assert response.status_code == 400
    logged_client.post("/logout", headers=headers(logged_client))
    assert client.post(f"/api/catalog/media/{media.id}/midi").status_code in (401, 303)


@pytest.mark.parametrize("role", ["unknown"])
def test_rejects_unknown_stems(db_session, user, midi_env, role):
    media = stem(db_session, user, role)
    with pytest.raises(stem_midi.MidiError, match="supportato"):
        stem_midi.enqueue(db_session, media, user.id)


def test_invalid_sources_and_feature_disabled(db_session, user, midi_env, monkeypatch):
    media = stem(db_session, user)
    media.role = "master"
    db_session.commit()
    with pytest.raises(stem_midi.MidiError, match="stem"):
        stem_midi.enqueue(db_session, media, user.id)
    monkeypatch.setattr(get_settings(), "sp_midi_enabled", False)
    with pytest.raises(stem_midi.MidiError, match="abilitato"):
        stem_midi.enqueue(db_session, media, user.id)


@pytest.mark.parametrize("duration", [0, 601])
def test_duration_bounds(db_session, user, midi_env, duration):
    media = stem(db_session, user)
    media.technical = {**media.technical, "duration": duration}
    db_session.commit()
    with pytest.raises(stem_midi.MidiError, match="Durata"):
        stem_midi.enqueue(db_session, media, user.id)


def test_enqueue_deduplicates_and_does_not_change_campaign_state(
    db_session, user, midi_env
):
    media = stem(db_session, user)
    first = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()
    again = stem_midi.enqueue(db_session, media, user.id)
    assert again.id == first.id
    assert again.kind == "stem_midi" and again.source_media_id == media.id


def fake_child(command, **kwargs):
    import pretty_midi

    directory = Path(command[4])
    midi = pretty_midi.PrettyMIDI()
    instrument = pretty_midi.Instrument(0)
    instrument.notes.append(pretty_midi.Note(100, 69, 0.1, 1.5))
    midi.instruments.append(instrument)
    midi.write(str(directory / "notes.mid"))
    with wave.open(str(directory / "preview.wav"), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(22050)
        audio.writeframes(b"\x00\x00" * 22050 * 2)
    (directory / "midi-result.json").write_text(
        json.dumps({"note_count": 1, "duration": 2})
    )
    return subprocess.CompletedProcess(command, 0, "", "")


def test_worker_publishes_pair_and_expiry_regenerates(
    db_session, user, midi_env, monkeypatch
):
    pytest.importorskip("pretty_midi")
    media = stem(db_session, user, title="Preludio / prova")
    original = archive.media_path(media).read_bytes()
    job = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()
    monkeypatch.setattr(process, "run", fake_child)
    factory = sessionmaker(bind=db_session.bind, expire_on_commit=False)
    execute(factory, job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    result = stem_midi.result_payload(db_session, job)
    midi = db_session.get(Asset, job.output_id)
    preview = db_session.get(Asset, result["preview_asset_id"])
    assert result["note_count"] == 1 and result["progress"] == 100
    assert midi.original_filename == "Preludio prova-stem-pianoforte-v1.mid"
    assert midi.content_type == "audio/midi" and preview.content_type == "audio/wav"
    assert midi.derived_from_media_id == media.id == preview.derived_from_media_id
    assert Path(midi.storage_path).read_bytes()[:4] == b"MThd"
    assert hashlib.sha256(original).hexdigest() == media.sha256
    assert archive.media_path(media).read_bytes() == original
    assert stem_midi.enqueue(db_session, media, user.id).id == job.id
    from app.services import generation as g

    midi.expires_at = g.now()
    db_session.commit()
    assert not stem_midi.result_payload(db_session, job)["output_available"]
    assert stem_midi.enqueue(db_session, media, user.id).attempt == 2


def test_no_notes_does_not_publish_empty_midi(db_session, user, midi_env, monkeypatch):
    media = stem(db_session, user)
    job = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()
    monkeypatch.setattr(
        process,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 3, "", ""),
    )
    execute(sessionmaker(bind=db_session.bind, expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "failed" and job.output_id is None
    assert "Nessuna nota" in job.error


def test_midi_tab_has_separate_runs_and_waveform(
    logged_client, db_session, user, midi_env
):
    media = stem(db_session, user)
    response = logged_client.get(f"/brani/{media.track_id}")
    assert response.status_code == 200
    assert (
        response.text.index('data-section="audio-stem"')
        < response.text.index('data-section="audio-midi"')
        < response.text.index('data-section="audio-mp3"')
    )
    assert "data-midi-run" in response.text
    panel = response.text.split('id="audio-midi"', 1)[1].split('id="audio-mp3"', 1)[0]
    assert 'class="stem-workspace midi-workspace"' in panel
    assert 'class="midi-bank"' in panel
    assert "data-midi-audio" in panel and "data-midi-source" not in panel
    assert 'aria-disabled="true"' in panel.split('class="midi-export"', 1)[1].split(
        "</section>", 1
    )[0]
    assert (
        f'data-stem-waveform="/api/catalog/media/{media.id}/waveform?stereo=true"'
        in response.text
    )
    assert panel.index("data-waveform-status") < panel.index("data-stem-waveform")
    player = panel.split('class="midi-player"', 1)[1].split("</div>", 1)[0]
    assert player.index("data-midi-audio") < player.index("data-midi-generate")
    assert 'aria-label="Genera MIDI' in player and '<svg' in player
    assert 'class="button button-primary disabled" disabled' in response.text
    waveform = logged_client.get(f"/api/catalog/media/{media.id}/waveform")
    assert waveform.status_code == 200
    assert max(abs(value) for value in waveform.json()["data"][0]) == 0


def test_real_cpu_transcription_and_silent_input(tmp_path):
    pytest.importorskip("basic_pitch")
    import numpy as np
    import pretty_midi
    import soundfile as sf

    from app.services.midi_child import transcribe

    rate = 22050
    time = np.arange(rate * 4) / rate
    envelope = np.minimum(time / 0.05, 1) * np.minimum((4 - time) / 0.1, 1)
    tone = 0.3 * np.sin(2 * np.pi * 440 * time) * envelope
    path = tmp_path / "tone.wav"
    sf.write(path, tone, rate)
    output = tmp_path / "notes"
    output.mkdir()
    assert transcribe(path, output, "piano", 4)
    notes = pretty_midi.PrettyMIDI(str(output / "notes.mid")).instruments[0].notes
    assert any(note.pitch == 69 for note in notes)
    preview, sample_rate = sf.read(output / "preview.wav")
    assert len(preview) == rate * 4 and sample_rate == rate
    assert np.max(np.abs(preview)) > 0.1
    silent = tmp_path / "silent.wav"
    sf.write(silent, np.zeros(rate * 2), rate)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert not transcribe(silent, empty, "piano", 2)
    assert not (empty / "notes.mid").exists()


def test_waveform_keeps_high_notes_and_opposite_channels(
    logged_client, db_session, user, midi_env
):
    import numpy as np
    import soundfile as sf

    media = stem(db_session, user)
    time = np.arange(22050 * 2) / 22050
    signal = 0.6 * np.sin(2 * np.pi * 3000 * time)
    path = archive.media_path(media)
    sf.write(
        path, np.column_stack([signal, -signal]), 22050, subtype="PCM_16", format="WAV"
    )
    media.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    db_session.commit()
    response = logged_client.get(f"/api/catalog/media/{media.id}/waveform?stereo=true")
    assert response.status_code == 200
    channels = response.json()["data"]
    assert len(channels) == 2
    assert all(max(abs(value) for value in peaks) > 0.5 for peaks in channels)
    merged = logged_client.get(f"/api/catalog/media/{media.id}/waveform").json()["data"][
        0
    ]
    assert max(abs(value) for value in merged) > 0.5


def test_api_enqueue_and_invalid_ids(
    logged_client, db_session, user, midi_env, monkeypatch
):
    from app.api import catalog

    monkeypatch.setattr(catalog, "kick_dispatcher", lambda: None)
    media = stem(db_session, user)
    response = logged_client.post(
        f"/api/catalog/media/{media.id}/midi", json={}, headers=headers(logged_client)
    )
    assert response.status_code == 200
    again = logged_client.post(
        f"/api/catalog/media/{media.id}/midi", json={}, headers=headers(logged_client)
    )
    assert again.json()["id"] == response.json()["id"]
    missing = logged_client.post(
        "/api/catalog/media/99999999/midi", json={}, headers=headers(logged_client)
    )
    assert missing.status_code == 404
    media.stem_role = "unknown"
    db_session.commit()
    unsupported = logged_client.post(
        f"/api/catalog/media/{media.id}/midi", json={}, headers=headers(logged_client)
    )
    assert unsupported.status_code == 409


def test_deleting_source_cancels_midi_before_publish(
    db_session, user, midi_env, monkeypatch
):
    pytest.importorskip("pretty_midi")
    media = stem(db_session, user)
    job = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()

    def delete_during_transcription(command, **kwargs):
        result = fake_child(command, **kwargs)
        archive.delete(db_session, media, user.id)
        db_session.commit()
        return result

    monkeypatch.setattr(process, "run", delete_during_transcription)
    execute(sessionmaker(bind=db_session.bind, expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "cancelled" and job.output_id is None


def test_pair_download_preview_and_delete_source(
    logged_client, db_session, user, midi_env, monkeypatch
):
    pytest.importorskip("pretty_midi")
    media = stem(db_session, user)
    job = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()
    real_run = process.run
    monkeypatch.setattr(process, "run", fake_child)
    execute(sessionmaker(bind=db_session.bind, expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    preview_id = job.payload["preview_asset_id"]
    page = logged_client.get(f"/brani/{media.track_id}").text
    card = page.split("data-midi-stem", 1)[1].split("</section>", 1)[0]
    assert f'src="/api/assets/{preview_id}/preview"' in card
    assert f'href="/api/assets/{job.output_id}/export" download' in card
    assert "data-midi-source" not in card and "data-midi-generate" not in card
    assert "data-job-timer" not in card and "progressbar" not in card
    assert ">Scarica MIDI<" not in card and " note</span>" not in card
    # Export sanitization uses real FFmpeg, not our worker stub.
    monkeypatch.setattr(process, "run", real_run)
    download = logged_client.get(f"/api/assets/{job.output_id}/export")
    assert download.status_code == 200 and download.content[:4] == b"MThd"
    assert "pianoforte" in download.headers["content-disposition"]
    preview = logged_client.get(
        f"/api/assets/{preview_id}/preview", headers={"Range": "bytes=0-99"}
    )
    assert preview.status_code == 206 and len(preview.content) == 100
    assets = [db_session.get(Asset, job.output_id), db_session.get(Asset, preview_id)]
    paths = [Path(asset.storage_path) for asset in assets]
    archive.delete(db_session, media, user.id)
    db_session.commit()
    assert all(not path.exists() for path in paths)
    assert logged_client.get(f"/api/assets/{job.output_id}/export").status_code == 410


@pytest.mark.parametrize("role", ["piano", "drums"])
def test_real_worker_subprocess_publishes_midi(db_session, user, midi_env, role):
    pytest.importorskip("basic_pitch")
    import numpy as np
    import pretty_midi
    import soundfile as sf

    media = stem(db_session, user, role)
    time = np.arange(22050 * 2) / 22050
    signal = 0.3 * np.sin(2 * np.pi * 440 * time)
    if role == "drums":
        signal = np.zeros(len(time))
        hit_time = np.arange(22050 // 4) / 22050
        hit = 0.7 * np.sin(2 * np.pi * 80 * hit_time) * np.exp(-30 * hit_time)
        for onset in (0.3, 0.9, 1.5):
            offset = round(onset * 22050)
            signal[offset : offset + len(hit)] += hit
    source = archive.media_path(media)
    sf.write(source, signal, 22050, subtype="PCM_16", format="WAV")
    media.sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    db_session.commit()
    job = stem_midi.enqueue(db_session, media, user.id)
    db_session.commit()
    execute(sessionmaker(bind=db_session.bind, expire_on_commit=False), job.id)
    db_session.expire_all()
    job = db_session.get(GenerationJob, job.id)
    assert job.state == "succeeded", job.error
    asset = db_session.get(Asset, job.output_id)
    notes = pretty_midi.PrettyMIDI(asset.storage_path).instruments[0].notes
    assert any(note.pitch == (36 if role == "drums" else 69) for note in notes)
    assert stem_midi.result_payload(db_session, job)["preview_asset_id"] is not None
    assert hashlib.sha256(source.read_bytes()).hexdigest() == media.sha256


def test_drums_enqueue_uses_dedicated_engine(db_session, user, midi_env):
    media = stem(db_session, user, "drums")
    job = stem_midi.enqueue(db_session, media, user.id)
    assert job.payload["engine"] == "drumscript-0.2.1-dsp-gm-v1"
    assert stem_midi.enqueue(db_session, media, user.id).id == job.id


def test_real_drum_transcription_and_preview(tmp_path):
    import numpy as np
    import pretty_midi
    import soundfile as sf

    from app.services.midi_child import transcribe

    rate, duration = 44100, 4
    audio = np.zeros(rate * duration)
    time = np.arange(rate // 4) / rate
    kick = 0.7 * np.sin(2 * np.pi * 80 * time) * np.exp(-time * 30)
    for onset in (0.5, 1.5, 2.5):
        offset = int(onset * rate)
        audio[offset : offset + len(kick)] += kick
    source = tmp_path / "drums.wav"
    sf.write(source, audio, rate)
    assert transcribe(source, tmp_path, "drums", duration)
    midi = pretty_midi.PrettyMIDI(str(tmp_path / "notes.mid"))
    assert all(item.is_drum for item in midi.instruments)
    notes = midi.instruments[0].notes
    assert len(notes) == 3
    assert all(note.pitch == 36 for note in notes)
    assert all(
        abs(note.start - onset) < 0.09
        for note, onset in zip(notes, (0.5, 1.5, 2.5), strict=True)
    )
    preview, preview_rate = sf.read(tmp_path / "preview.wav")
    assert preview_rate == 22050 and len(preview) == duration * preview_rate
    assert np.max(np.abs(preview)) > 0.5
    assert np.max(np.abs(preview[: int(0.4 * preview_rate)])) == 0
    sf.write(source, np.zeros(rate * duration), rate)
    silence = tmp_path / "silence"
    silence.mkdir()
    assert not transcribe(source, silence, "drums", duration)
    assert not (silence / "notes.mid").exists()


def test_drum_preview_distinguishes_hits_and_velocity():
    import numpy as np
    import pretty_midi

    from app.services.drum_midi import render

    def signal(pitch, velocity):
        midi = pretty_midi.PrettyMIDI()
        drum = pretty_midi.Instrument(0, is_drum=True)
        drum.notes.append(pretty_midi.Note(velocity, pitch, 0, 0.1))
        midi.instruments.append(drum)
        return render(midi, 22050, 22050)

    kick = signal(36, 100)
    assert not np.allclose(kick, signal(42, 100))
    assert np.allclose(signal(36, 50), kick * 0.5)


@pytest.fixture
def ready_midi_run(db_session, user, midi_env, monkeypatch):
    from app.api import catalog

    first = stem(db_session, user, "piano", "Preludio completo")
    sources = [first]
    for role in ("guitar", "bass", "vocals", "other", "drums"):
        media = archive.store(
            db_session,
            first.track_id,
            user.id,
            "stem",
            io.BytesIO(archive.media_path(first).read_bytes()),
            "source.wav",
        )
        media.stem_role = role
        sources.append(media)
    db_session.commit()

    real_run = process.run

    def child(command, **kwargs):
        import pretty_midi

        if "app.services.midi_child" not in command:
            return real_run(command, **kwargs)
        result = fake_child(command, **kwargs)
        path = Path(command[4]) / "notes.mid"
        midi = pretty_midi.PrettyMIDI(str(path))
        if command[5] == "drums":
            midi.instruments[0].is_drum = True
            midi.instruments[0].notes[0].pitch = 36
        midi.write(str(path))
        return result

    monkeypatch.setattr(process, "run", child)
    jobs = []
    for media in sources:
        job = stem_midi.enqueue(db_session, media, user.id)
        db_session.commit()
        execute(sessionmaker(bind=db_session.bind, expire_on_commit=False), job.id)
        db_session.expire_all()
        assert db_session.get(GenerationJob, job.id).state == "succeeded"
        jobs.append(db_session.get(GenerationJob, job.id))
    track = db_session.get(Track, first.track_id)
    run = catalog.detail(db_session, track, user.id)["stem_runs"][0]
    return track, sources, jobs, run["id"]


def test_complete_midi_has_named_instruments_and_synced_drums(
    logged_client, db_session, user, midi_env, ready_midi_run
):
    import mido
    import pretty_midi

    track, sources, jobs, run_id = ready_midi_run
    before = [
        hashlib.sha256(archive.media_path(source).read_bytes()).hexdigest()
        for source in sources
    ]
    url = f"/api/catalog/tracks/{track.id}/midi-complete?run_id={run_id}"
    response = logged_client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/midi")
    assert response.headers["cache-control"] == "private, no-store"
    assert (
        "Preludio completo-midi-completo.mid" in response.headers["content-disposition"]
    )
    midi = pretty_midi.PrettyMIDI(io.BytesIO(response.content))
    assert {item.name for item in midi.instruments} == {
        "Pianoforte",
        "Chitarra",
        "Basso",
        "Voce",
        "Altro",
        "Batteria",
    }
    by_name = {item.name: item for item in midi.instruments}
    assert by_name["Chitarra"].program == 24 and by_name["Basso"].program == 32
    assert by_name["Voce"].program == 53
    assert by_name["Batteria"].is_drum and by_name["Batteria"].notes[0].pitch == 36
    assert all(abs(item.notes[0].start - 0.1) < 0.003 for item in midi.instruments)
    assert all(abs(item.notes[0].end - 1.5) < 0.003 for item in midi.instruments)
    raw = mido.MidiFile(file=io.BytesIO(response.content))
    assert raw.type == 1 and len(raw.tracks) == 7
    drum = next(t for t in raw.tracks if t.name == "Batteria")
    assert all(msg.channel == 9 for msg in drum if hasattr(msg, "channel"))
    assert before == [
        hashlib.sha256(archive.media_path(source).read_bytes()).hexdigest()
        for source in sources
    ]
    assert (
        "Scarica MIDI degli strumenti pronti"
        in logged_client.get(f"/brani/{track.id}").text
    )
    assert url in logged_client.get(f"/brani/{track.id}").text


def test_complete_midi_excludes_expired_and_rejects_other_track_run(
    logged_client, db_session, user, midi_env, ready_midi_run
):
    from datetime import timedelta

    import pretty_midi

    from app.services import generation as g

    track, sources, jobs, run_id = ready_midi_run
    asset = db_session.get(Asset, jobs[0].output_id)
    asset.expires_at = g.now() - timedelta(seconds=1)
    db_session.commit()
    response = logged_client.get(
        f"/api/catalog/tracks/{track.id}/midi-complete?run_id={run_id}"
    )
    assert response.status_code == 200
    assert len(pretty_midi.PrettyMIDI(io.BytesIO(response.content)).instruments) == 5
    other = stem(db_session, user)
    wrong = logged_client.get(
        f"/api/catalog/tracks/{other.track_id}/midi-complete?run_id={run_id}"
    )
    assert wrong.status_code == 404
    assert (
        logged_client.get(
            f"/api/catalog/tracks/{track.id}/midi-complete?run_id=999999"
        ).status_code
        == 404
    )


def test_complete_midi_requires_login_and_ready_output(
    client, logged_client, db_session, user, midi_env, ready_midi_run
):
    from datetime import timedelta

    from app.services import generation as g

    track, sources, jobs, run_id = ready_midi_run
    url = f"/api/catalog/tracks/{track.id}/midi-complete?run_id={run_id}"
    for job in jobs:
        db_session.get(Asset, job.output_id).expires_at = g.now() - timedelta(seconds=1)
    db_session.commit()
    assert logged_client.get(url).status_code == 409
    logged_client.post("/logout", headers=headers(logged_client))
    assert client.get(url).status_code == 401


def test_complete_midi_rejects_tampered_artifact(
    logged_client, db_session, midi_env, ready_midi_run
):
    track, sources, jobs, run_id = ready_midi_run
    asset = db_session.get(Asset, jobs[0].output_id)
    Path(asset.storage_path).write_bytes(b"not midi")
    response = logged_client.get(
        f"/api/catalog/tracks/{track.id}/midi-complete?run_id={run_id}"
    )
    assert response.status_code == 409
    assert "Traceback" not in response.text


def test_complete_midi_accepts_current_separation_job(
    logged_client, db_session, midi_env, ready_midi_run
):
    import pretty_midi

    track, sources, jobs, legacy_id = ready_midi_run
    run = GenerationJob(
        campaign_id=jobs[0].campaign_id,
        kind="stems",
        state="succeeded",
        key="complete-midi-separation-test",
        payload={"output_media_ids": {source.stem_role: source.id for source in sources}},
    )
    db_session.add(run)
    db_session.commit()
    response = logged_client.get(
        f"/api/catalog/tracks/{track.id}/midi-complete?run_id={run.id}"
    )
    assert response.status_code == 200
    assert len(pretty_midi.PrettyMIDI(io.BytesIO(response.content)).instruments) == 6
    assert (
        logged_client.get(
            f"/api/catalog/tracks/{track.id}/midi-complete?run_id={legacy_id}"
        ).status_code
        == 404
    )


def test_midi_enabled_by_default_but_explicit_disable_is_respected(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("SP_MIDI_ENABLED", raising=False)
    assert Settings(_env_file=None, sp_env="dev").sp_midi_enabled
    monkeypatch.setenv("SP_MIDI_ENABLED", "false")
    assert not Settings(_env_file=None, sp_env="dev").sp_midi_enabled


@pytest.mark.parametrize("query", ["stem_run", "midi_run", "", "invalid"])
def test_midi_reuses_existing_stem_selection(
    logged_client, db_session, user, midi_env, query
):
    first = stem(db_session, user)
    second = archive.store(
        db_session,
        first.track_id,
        user.id,
        "stem",
        io.BytesIO(archive.media_path(first).read_bytes()),
        "source.wav",
    )
    second.stem_role = "piano"
    db_session.commit()
    suffix = (
        f"?{query}={-first.id}"
        if query in ("stem_run", "midi_run")
        else "?stem_run=999999"
        if query == "invalid"
        else ""
    )
    response = logged_client.get(f"/brani/{first.track_id}{suffix}")
    assert response.status_code == 200
    expected = -first.id if query in ("stem_run", "midi_run") else -second.id
    for selector in ("data-midi-run", "data-stem-run"):
        options = response.text.split(f"<select {selector}>")[1].split("</select>")[0]
        assert f'<option value="{expected}" selected>' in options
    assert "MIDI · Test" not in response.text
    assert "Test MIDI" not in response.text
    selected_media_id = first.id if expected == -first.id else second.id
    assert f'data-midi-generate="{selected_media_id}"' in response.text
