"""SIP-0040: sei sorgenti e banco di ascolto."""

from __future__ import annotations

import hashlib
import io
import subprocess
import wave
from datetime import timedelta
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import Asset, AssetKind, AssetState, GenerationJob, Track
from app.services import audio_preview, stems, vault
from app.services import generation as g
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    monkeypatch.setattr(settings, "sp_stems_enabled", True)
    return tmp_path


@pytest.fixture
def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 44100 * 2)
    return out.getvalue()


def _stem(session, user, track, wav_bytes, role="vocals"):
    media = archive.store(
        session, track.id, user.id, "stem", io.BytesIO(wav_bytes), f"{role}.wav"
    )
    media.stem_role = role
    session.commit()
    return media


@pytest.fixture
def track(db_session):
    row = Track(title="Brano stem", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


# ── sorgenti ────────────────────────────────────────────────────────────────


def test_six_sources_are_declared():
    assert stems.STEM_NAMES == ("vocals", "drums", "bass", "guitar", "piano", "other")
    assert set(stems.STEM_LABELS) == set(stems.STEM_NAMES)


def test_other_survives_as_a_real_source():
    """Non e' un residuo vuoto: raccoglie fiati, archi e sintetizzatori."""
    assert "other" in stems.STEM_NAMES
    assert stems.STEM_LABELS["other"] == "Altro"


def test_the_four_source_names_remain_known_for_old_separations():
    assert set(stems.LEGACY_STEM_NAMES) <= set(stems.STEM_NAMES)


# ── verifica dei pesi ───────────────────────────────────────────────────────


def test_the_published_prefix_matches_the_pinned_hash():
    """Il nome del file pubblicato porta l'inizio dell'impronta: devono coincidere."""
    prefix = stems.MODEL_FILENAME.split("-")[1].split(".")[0]
    assert stems.MODEL_SHA256.startswith(prefix)
    assert len(stems.MODEL_SHA256) == 64


def test_missing_weights_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_stems_model_path", str(tmp_path / "vuoto"))
    (tmp_path / "vuoto").mkdir()
    with pytest.raises(stems.StemsError, match="mancanti"):
        stems.verify_model()


def test_weights_of_the_wrong_size_are_refused(tmp_path, monkeypatch):
    directory = tmp_path / "pesi"
    directory.mkdir()
    (directory / stems.MODEL_FILENAME).write_bytes(b"non sono i pesi")
    monkeypatch.setattr(get_settings(), "sp_stems_model_path", str(directory))
    with pytest.raises(stems.StemsError, match="dimensione"):
        stems.verify_model()


def test_weights_with_the_right_size_but_wrong_content_are_refused(tmp_path, monkeypatch):
    """La dimensione da sola non basta: conta l'impronta."""
    directory = tmp_path / "pesi2"
    directory.mkdir()
    (directory / stems.MODEL_FILENAME).write_bytes(b"\x00" * stems.MODEL_SIZE)
    monkeypatch.setattr(get_settings(), "sp_stems_model_path", str(directory))
    with pytest.raises(stems.StemsError, match="Hash"):
        stems.verify_model()


def test_the_bag_file_names_the_pinned_signature(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_stems_model_path", str(tmp_path / "bag"))
    directory = tmp_path / "bag"
    directory.mkdir()
    stems._write_bag(directory)
    written = (directory / f"{stems.MODEL}.yaml").read_text()
    assert stems.MODEL_SIGNATURE in written


# ── anteprime compresse ─────────────────────────────────────────────────────


def test_preview_is_compressed_and_shorter_to_transfer(
    db_session, user, track, archive_env, wav_bytes
):
    stem = _stem(db_session, user, track, wav_bytes)
    preview = audio_preview.preview_path(stem)
    assert preview.is_file()
    assert preview.stat().st_size < stem.size_bytes

    # Stessa durata: e' la stessa musica, solo compressa.
    def duration(path):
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

    assert duration(preview) == pytest.approx(duration(archive.media_path(stem)), abs=0.2)


def test_preview_is_cached_and_not_rebuilt(
    db_session, user, track, archive_env, wav_bytes
):
    stem = _stem(db_session, user, track, wav_bytes)
    first = audio_preview.preview_path(stem)
    stamp = first.stat().st_mtime_ns
    assert audio_preview.preview_path(stem).stat().st_mtime_ns == stamp


def test_preview_disappears_with_its_stem(
    db_session, user, track, archive_env, wav_bytes
):
    stem = _stem(db_session, user, track, wav_bytes)
    preview = audio_preview.preview_path(stem)
    assert preview.is_file()
    archive.delete(db_session, stem, user.id)
    db_session.commit()
    assert not preview.is_file()


def test_a_master_has_no_compact_preview_route(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Si ascolta compresso solo lo stem: il master resta sulla via senza perdita."""
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()
    assert (
        logged_client.get(f"/api/catalog/media/{master.id}/preview-compact").status_code
        == 409
    )


def test_compact_preview_requires_a_session(
    client, logged_client, db_session, user, track, archive_env, wav_bytes
):
    stem = _stem(db_session, user, track, wav_bytes)
    assert (
        logged_client.get(f"/api/catalog/media/{stem.id}/preview-compact").status_code
        == 200
    )
    client.cookies.clear()
    assert client.get(f"/api/catalog/media/{stem.id}/preview-compact").status_code == 401


def test_compact_preview_supports_seeking(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Il banco deve potersi spostare nel brano, quindi servono i range."""
    stem = _stem(db_session, user, track, wav_bytes)
    full = logged_client.get(f"/api/catalog/media/{stem.id}/preview-compact")
    assert full.headers["accept-ranges"] == "bytes"
    partial = logged_client.get(
        f"/api/catalog/media/{stem.id}/preview-compact",
        headers={"Range": "bytes=0-99"},
    )
    assert partial.status_code == 206 and len(partial.content) == 100


@pytest.mark.parametrize("role,label", [("vocals", "voce"), ("piano", "pianoforte")])
def test_download_still_serves_the_lossless_file(
    logged_client, db_session, user, track, archive_env, wav_bytes, role, label
):
    stem = _stem(db_session, user, track, wav_bytes, role=role)
    got = logged_client.get(f"/api/catalog/media/{stem.id}/download")
    assert got.status_code == 200
    assert got.content == wav_bytes
    assert got.headers["content-disposition"] == (
        f'attachment; filename="Brano stem-track-{track.id}-'
        f'stem-{label}-v{stem.version}.wav"'
    )


def test_the_label_reaches_the_dossier(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    _stem(db_session, user, track, wav_bytes, role="piano")
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    row = next(m for m in detail["media"] if m["role"] == "stem")
    assert row["stem_role"] == "piano" and row["stem_label"] == "Pianoforte"


def test_previews_do_not_count_against_the_track_capacity(
    db_session, user, track, archive_env, wav_bytes
):
    """L'anteprima e' una cache, non una versione d'archivio."""
    stem = _stem(db_session, user, track, wav_bytes)
    used = archive.capacity(db_session)["used"]
    audio_preview.preview_path(stem)
    assert archive.capacity(db_session)["used"] == used


def test_preview_key_follows_the_source_digest(
    db_session, user, track, archive_env, wav_bytes
):
    stem = _stem(db_session, user, track, wav_bytes)
    expected = hashlib.sha256(
        f"{stem.sha256}:{audio_preview.BITRATE_KBPS}:clean-v1".encode()
    ).hexdigest()
    assert Path(audio_preview.preview_path(stem)).stem == expected


# ── forma del comando (SIP-0040, revisione 2026-09-20) ──────────────────────


def test_the_transport_follows_the_shape_of_a_player(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """Riproduzione, tempo, posizione e volume, in quest'ordine."""
    _stem(db_session, user, track, wav_bytes)
    page = logged_client.get(f"/brani/{track.id}").text
    transport = page.split('class="stem-bench-transport"', 1)[1].split("</div>", 1)[0]
    order = [
        transport.index("data-stem-play"),
        transport.index("data-stem-clock"),
        transport.index("data-stem-seek"),
        transport.index("data-stem-master-volume"),
    ]
    assert order == sorted(order), transport


def test_position_and_volume_say_what_they_are(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    """La domanda dell'autore era se quel cursore fosse il volume."""
    _stem(db_session, user, track, wav_bytes)
    page = logged_client.get(f"/brani/{track.id}").text
    assert 'aria-label="Posizione nel brano"' in page
    assert 'aria-label="Volume del banco"' in page
    # Il comando parla anche quando l'icona ha sostituito la scritta.
    assert 'aria-label="Ascolta tutte le sorgenti"' in page


def test_the_bank_volume_starts_at_full_and_is_a_percentage(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    _stem(db_session, user, track, wav_bytes)
    page = logged_client.get(f"/brani/{track.id}").text
    control = page.split("data-stem-master-volume", 1)[1].split(">", 1)[0]
    assert 'min="0"' in control and 'max="100"' in control and 'value="100"' in control


def test_legacy_runs_do_not_mix_duplicate_instruments(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    first = _stem(db_session, user, track, wav_bytes, "vocals")
    _stem(db_session, user, track, wav_bytes, "piano")
    second = _stem(db_session, user, track, wav_bytes, "vocals")
    _stem(db_session, user, track, wav_bytes, "piano")
    info = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert len(info["stem_runs"]) == 2
    assert all(len(run["media"]) == 2 for run in info["stem_runs"])
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-stem-id="{second.id}"' in page
    assert f'data-stem-id="{first.id}"' not in page
    previous = logged_client.get(
        f"/brani/{track.id}?stem_run={info['stem_runs'][1]['id']}"
    ).text
    assert f'data-stem-id="{first.id}"' in previous
    assert f'data-stem-id="{second.id}"' not in previous


def test_completed_runs_are_grouped_and_selected(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    source = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    first = stems.enqueue(db_session, source, user.id)
    vocals1 = _stem(db_session, user, track, wav_bytes)
    first.state = "succeeded"
    first.payload = {**first.payload, "output_media_ids": {"vocals": vocals1.id}}
    db_session.commit()
    second = stems.enqueue(db_session, source, user.id, quality="accurate")
    vocals2 = _stem(db_session, user, track, wav_bytes)
    second.state = "succeeded"
    second.payload = {**second.payload, "output_media_ids": {"vocals": vocals2.id}}
    db_session.commit()
    runs = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["stem_runs"]
    assert [run["id"] for run in runs] == [second.id, first.id]
    assert "Accurata" in runs[0]["label"]
    assert "master v1" in runs[0]["label"]
    page = logged_client.get(f"/brani/{track.id}?stem_run={first.id}").text
    panel = page.split('id="audio-stem"', 1)[1].split('id="audio-midi"', 1)[0]
    assert panel.index("data-stem-bench") < panel.index("data-stem-backing")
    assert "Audio sorgente meno lo strumento scelto" not in panel
    assert f'data-stem-id="{vocals1.id}"' in page
    assert f'data-stem-id="{vocals2.id}"' not in page


def test_stem_progress_and_timer_are_inside_stem_tab(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    source = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    job = stems.enqueue(db_session, source, user.id, quality="accurate")
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    tab = page.split('id="audio-stem"', 1)[1].split("</section>", 1)[0]
    assert f'data-generation-job="{job.id}"' in tab
    assert 'aria-label="Avanzamento separazione stem"' in tab
    assert "data-job-progress-bar" in tab
    assert "data-job-timer" in tab
    assert 'data-running="true"' in tab
    assert page.count(f'data-generation-job="{job.id}"') == 1


def test_finished_job_history_moves_to_archive(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    source = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    job = stems.enqueue(db_session, source, user.id, quality="accurate")
    job.state = "failed"
    job.error = "Errore di prova <script>"
    db_session.commit()
    dossier = logged_client.get(f"/brani/{track.id}").text
    assert f'data-generation-job="{job.id}"' not in dossier
    response = logged_client.get("/archivio")
    assert response.status_code == 200
    page = response.text
    assert "Registro lavorazioni" in page
    assert f'data-generation-job="{job.id}"' in page
    assert 'data-job-action="retry"' in page
    assert "Errore di prova &lt;script&gt;" in page
    assert logged_client.get("/archivio?job_page=0").status_code == 422


def _two_runs(session, user, track, data):
    source = archive.store(
        session, track.id, user.id, "master", io.BytesIO(data), "master.wav"
    )
    groups = []
    for quality in ("standard", "accurate"):
        job = stems.enqueue(session, source, user.id, quality=quality)
        members = [
            _stem(session, user, track, data, role) for role in ("vocals", "piano")
        ]
        for member in members:
            member.source_media_id = source.id
        job.state = "succeeded"
        job.payload = {
            **job.payload,
            "output_media_ids": {member.stem_role: member.id for member in members},
        }
        session.commit()
        groups.append((job, members))
    return source, groups


def test_delete_one_run_keeps_master_and_other_run(
    logged_client, db_session, user, track, archive_env, wav_bytes, monkeypatch
):
    source, groups = _two_runs(db_session, user, track, wav_bytes)
    first, members = groups[0]
    second, remaining = groups[1]
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    root = vault.vault_root()

    def derivative(name, media_id):
        path = root / name
        path.write_bytes(wav_bytes)
        asset = Asset(
            track_id=track.id,
            original_filename=name,
            content_type="audio/wav",
            size_bytes=len(wav_bytes),
            sha256=hashlib.sha256(wav_bytes).hexdigest(),
            storage_path=str(path),
            kind=AssetKind.DERIVED,
            state=AssetState.UPLOADED,
            derived_from_media_id=media_id,
            expires_at=g.now() + timedelta(hours=24),
        )
        db_session.add(asset)
        db_session.flush()
        return asset

    midi = derivative("midi.wav", members[0].id)
    base = derivative("base.wav", source.id)
    other_base = derivative("other-base.wav", source.id)
    campaign_id = first.campaign_id
    active_midi = GenerationJob(
        campaign_id=campaign_id,
        source_media_id=members[0].id,
        kind="stem_midi",
        key=g.digest(["delete-midi", first.id]),
        payload={},
    )
    active_base = GenerationJob(
        campaign_id=campaign_id,
        source_media_id=source.id,
        kind="stem_backing",
        key=g.digest(["delete-base", first.id]),
        payload={"run_id": first.id},
        output_id=base.id,
    )
    kept_base = GenerationJob(
        campaign_id=campaign_id,
        source_media_id=source.id,
        kind="stem_backing",
        key=g.digest(["keep-base", second.id]),
        payload={"run_id": second.id},
        state="succeeded",
        output_id=other_base.id,
    )
    db_session.add_all([active_midi, active_base, kept_base])
    db_session.commit()
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    url = f"/api/catalog/tracks/{track.id}/stem-runs/{first.id}"
    response = logged_client.request(
        "DELETE", url, json={"confirm": True}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["deleted_media_ids"] == sorted(member.id for member in members)
    db_session.expire_all()
    assert all(not archive.available(member) for member in members)
    assert all(archive.available(member) for member in remaining)
    assert archive.available(source)
    assert archive.media_path(source).read_bytes() == wav_bytes
    assert midi.state == base.state == AssetState.PURGED
    assert (
        other_base.state == AssetState.UPLOADED
        and Path(other_base.storage_path).is_file()
    )
    assert active_midi.state == active_base.state == "cancel_requested"
    runs = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["stem_runs"]
    assert [run["id"] for run in runs] == [second.id]
    page = logged_client.get(f"/brani/{track.id}").text
    assert f'data-delete-stem-run="{second.id}"' in page


@pytest.mark.parametrize(
    "problem", ["csrf", "missing-confirm", "false-confirm", "other-track"]
)
def test_delete_run_rejects_unconfirmed_or_wrong_track(
    logged_client, db_session, user, track, archive_env, wav_bytes, problem
):
    source, groups = _two_runs(db_session, user, track, wav_bytes)
    job, members = groups[0]
    track_id = track.id
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    body = {"confirm": True}
    expected = 422
    if problem == "csrf":
        headers = {}
        expected = 400
    elif problem == "missing-confirm":
        body = {}
    elif problem == "false-confirm":
        body = {"confirm": False}
    else:
        other = Track(title="Other", catalog={})
        db_session.add(other)
        db_session.commit()
        track_id = other.id
        expected = 404
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{track_id}/stem-runs/{job.id}",
        json=body,
        headers=headers,
    )
    assert response.status_code == expected
    assert all(archive.available(member) for member in members)
    assert archive.available(source)


def test_delete_legacy_group_does_not_remove_adjacent_group(
    logged_client, db_session, user, track, archive_env, wav_bytes, monkeypatch
):
    for _ in range(2):
        _stem(db_session, user, track, wav_bytes, "vocals")
        _stem(db_session, user, track, wav_bytes, "piano")
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)
    runs = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["stem_runs"]
    selected = runs[0]
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{track.id}/stem-runs/{selected['id']}",
        json={"confirm": True},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["deleted_media_ids"] == sorted(
        item["id"] for item in selected["media"]
    )
    remaining = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["stem_runs"]
    assert len(remaining) == 1
    assert {item["id"] for item in remaining[0]["media"]} == {
        item["id"] for item in runs[1]["media"]
    }


def test_delete_run_requires_login(
    client, db_session, user, track, archive_env, wav_bytes
):
    _, groups = _two_runs(db_session, user, track, wav_bytes)
    response = client.request(
        "DELETE",
        f"/api/catalog/tracks/{track.id}/stem-runs/{groups[0][0].id}",
        json={"confirm": True},
        follow_redirects=False,
    )
    assert response.status_code in (401, 303)
