"""SIP-0034: copia MP3 taggata, derivato temporaneo e mai file di consegna."""

from __future__ import annotations

import io
import subprocess
import wave
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.models import (
    Asset,
    GenerationJob,
    Release,
    ReleaseTrack,
    Track,
    TrackCollection,
    TrackCollectionItem,
    TrackMedia,
)
from app.services import mp3_export
from app.services import track_archive as archive
from app.services.generation_runner import execute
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
        wav.writeframes(b"\x00\x00\x00\x00" * 44100 * 3)
    return out.getvalue()


@pytest.fixture
def track(db_session):
    row = Track(title="Brano senza release", catalog={"artist": "Interprete"})
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def cover_bytes(archive_env):
    path = archive_env / "cover.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=1000x1000",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


# ── nome del file ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("artist", "title", "expected"),
    [
        ("Sergio Casizzone", "Preludio 3", "Sergio Casizzone - Preludio 3.mp3"),
        # Separatori di percorso e risalite spariscono: il nome esce piatto.
        ("A/B", "../../etc/passwd", "A B - .. .. etc passwd.mp3"),
        ("Ünïcode", "Caffè", "Unicode - Caffe.mp3"),
        ("", "", "brano.mp3"),
        ("x", "a\nb", "x - ab.mp3"),
        ("  ", "-- .. --", "brano.mp3"),
    ],
)
def test_download_name_is_rebuilt_by_the_server(artist, title, expected):
    """Il nome non deriva mai da un nome fornito dall'utente."""
    assert mp3_export.safe_filename(artist, title) == expected


def test_tag_values_never_carry_control_characters():
    assert mp3_export._clean("a\x00b\tc") == "abc"
    assert len(mp3_export._clean("x" * 500)) == 250


# ── dati della revisione ────────────────────────────────────────────────────


def test_track_without_release_has_no_numbering(db_session, track, archive_env):
    tags = mp3_export.tags_for(db_session, track, None)
    assert tags["title"] == track.title
    assert tags["track"] == "" and tags["disc"] == "" and tags["album"] == ""


def test_release_supplies_album_and_numbering(db_session, track, archive_env):
    release = Release(title="Album Prova", kind="album", data={"artist": "Interprete"})
    db_session.add(release)
    db_session.flush()
    second = Track(title="Altro brano", catalog={})
    db_session.add(second)
    db_session.flush()
    db_session.add_all(
        [
            ReleaseTrack(release_id=release.id, track_id=track.id, disc=1, position=2),
            ReleaseTrack(release_id=release.id, track_id=second.id, disc=1, position=9),
        ]
    )
    db_session.commit()

    tags = mp3_export.tags_for(db_session, track, release)
    assert tags["album"] == "Album Prova"
    assert tags["album_artist"] == "Interprete"
    assert tags["track"] == "2/9"
    assert tags["disc"] == "1"


def test_playlist_and_manual_values_override_mp3_tags(db_session, track):
    playlist = TrackCollection(title="Midnight in Naples")
    db_session.add(playlist)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=playlist.id, track_id=track.id, position=3)
    )
    db_session.commit()

    tags = mp3_export.tags_for(
        db_session, track, None, playlist, track_number=7, year_override=2025
    )
    assert tags["album"] == "Midnight in Naples"
    assert tags["track"] == "7/1"
    assert tags["year"] == "2025"
    assert tags["collection_id"] == playlist.id


def test_review_lists_the_missing_fields(db_session, user, track, archive_env, wav_bytes):
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()
    review = mp3_export.review(db_session, master, None)
    assert "album" in review["missing"] and "track" in review["missing"]
    assert "title" not in review["missing"]
    assert review["bitrate_kbps"] == 320 and review["id3_version"] == 3


# ── generazione ─────────────────────────────────────────────────────────────


def _prepare(session, user, wav_bytes, cover_bytes, with_cover=True):
    track = Track(title="Preludio 3", catalog={"artist": "Sergio Casizzone"})
    session.add(track)
    session.flush()
    master = archive.store(
        session, track.id, user.id, "master", io.BytesIO(wav_bytes), "master.wav"
    )
    if with_cover:
        archive.store(
            session, track.id, user.id, "cover", io.BytesIO(cover_bytes), "cover.jpg"
        )
    track.selected_master_media_id = master.id
    session.commit()
    return track, master


def test_only_the_selected_master_can_be_exported(
    db_session, user, track, archive_env, wav_bytes
):
    """Una versione vecchia non si esporta: la copia segue il master attivo."""
    old_version = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "v1.wav"
    )
    archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes + b"\x00"), "v2.wav"
    )
    db_session.commit()
    db_session.refresh(track)
    assert track.selected_master_media_id != old_version.id
    with pytest.raises(mp3_export.Mp3ExportError):
        mp3_export.enqueue(db_session, old_version, user.id, None)
    with pytest.raises(mp3_export.Mp3ExportError):
        mp3_export.review(db_session, old_version, None)


def test_a_cover_is_not_required(db_session, user, archive_env, wav_bytes, cover_bytes):
    _, master = _prepare(db_session, user, wav_bytes, cover_bytes, with_cover=False)
    job = mp3_export.enqueue(db_session, master, user.id, None)
    assert job.payload["cover_media_id"] is None


def test_the_same_request_reuses_the_job(
    db_session, user, archive_env, wav_bytes, cover_bytes
):
    _, master = _prepare(db_session, user, wav_bytes, cover_bytes)
    first = mp3_export.enqueue(db_session, master, user.id, None)
    db_session.commit()
    assert mp3_export.enqueue(db_session, master, user.id, None).id == first.id


def test_a_release_from_another_track_is_refused(
    db_session, user, archive_env, wav_bytes, cover_bytes
):
    _, master = _prepare(db_session, user, wav_bytes, cover_bytes)
    other = Release(title="Non mio", kind="album", data={})
    db_session.add(other)
    db_session.commit()
    with pytest.raises(mp3_export.Mp3ExportError):
        mp3_export.enqueue(db_session, master, user.id, other.id)


def test_real_worker_produces_a_tagged_mp3(
    db_engine, archive_env, wav_bytes, cover_bytes
):
    from app.db import Base
    from app.models import User

    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    assert db_engine.url.database == get_settings().db_name_test
    try:
        with factory() as session:
            account = User(email="mp3@example.test", password_hash="unused")
            session.add(account)
            session.flush()
            track, master = _prepare(session, account, wav_bytes, cover_bytes)
            job = mp3_export.enqueue(session, master, account.id, None)
            session.commit()
            job_id, master_id = job.id, master.id

        execute(factory, job_id)

        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            asset = session.get(Asset, job.output_id)
            assert asset is not None and asset.content_type == "audio/mpeg"
            assert asset.original_filename == "Sergio Casizzone - Preludio 3.mp3"
            path = Path(asset.storage_path)
            raw = path.read_bytes()

            # Tag in testa, nessun blocco ID3v1 in coda, intestazione Xing/Info.
            assert raw[:3] == b"ID3" and raw[3] == 3
            assert raw[-128:-125] != b"TAG"
            # L'intestazione sta dopo il tag, non all'inizio del file: con la
            # copertina dentro, il tag da solo pesa decine di kilobyte.
            tag_size = (raw[6] << 21) | (raw[7] << 14) | (raw[8] << 7) | raw[9]
            after_tag = raw[tag_size + 10 : tag_size + 10 + 2000]
            assert b"Xing" in after_tag or b"Info" in after_tag

            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=bit_rate,duration:format_tags:stream=codec_type",
                    "-of",
                    "default=nw=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            assert "TAG:title=Preludio 3" in probe
            assert "TAG:artist=Sergio Casizzone" in probe
            assert "TAG:encoder=" not in probe
            assert "TAG:comment=" not in probe
            assert "codec_type=video" in probe  # copertina incorporata
            rows = [x for x in probe.splitlines() if x.startswith("bit_rate=")]
            bitrate = int(rows[0].split("=")[1])
            assert abs(bitrate - 320_000) < 32_000

            # Il master non e' cambiato e la copia non e' una versione d'archivio.
            source = session.get(TrackMedia, master_id)
            assert archive.available(source)
            assert (
                not session.query(TrackMedia)
                .filter(
                    TrackMedia.track_id == source.track_id,
                    TrackMedia.content_type == "audio/mpeg",
                )
                .count()
            )
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


# ── rotte ───────────────────────────────────────────────────────────────────


def test_routes_require_a_session(client, track):
    assert client.post("/api/catalog/media/1/mp3").status_code == 401
    assert client.get("/api/catalog/media/1/mp3-review").status_code == 401


def test_review_route_refuses_a_non_master(
    logged_client, db_session, user, track, archive_env, cover_bytes
):
    cover = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(cover_bytes), "c.jpg"
    )
    db_session.commit()
    assert (
        logged_client.get(f"/api/catalog/media/{cover.id}/mp3-review").status_code == 409
    )


def test_mp3_route_accepts_playlist_number_and_year(
    logged_client, db_session, user, track, archive_env, wav_bytes, monkeypatch
):
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    archive.select_master(db_session, master, user.id)
    playlist = TrackCollection(title="Midnight in Naples")
    db_session.add(playlist)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=playlist.id, track_id=track.id, position=1)
    )
    db_session.commit()
    monkeypatch.setattr("app.api.catalog.kick_dispatcher", lambda: None)

    page = logged_client.get(f"/brani/{track.id}").text
    assert f'value="collection:{playlist.id}"' in page
    response = logged_client.post(
        f"/api/catalog/media/{master.id}/mp3",
        headers=headers(logged_client),
        json={
            "collection_id": playlist.id,
            "track_number": 4,
            "year": 2024,
        },
    )
    assert response.status_code == 200
    job = db_session.get(GenerationJob, response.json()["id"])
    assert job.payload["tags"]["album"] == "Midnight in Naples"
    assert job.payload["tags"]["track"] == "4/1"
    assert job.payload["tags"]["year"] == "2024"


def test_dossier_offers_the_command_only_with_a_selected_master(
    logged_client, db_session, user, track, archive_env, wav_bytes
):
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["mp3_review"] is None

    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    track.selected_master_media_id = master.id
    db_session.commit()
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["mp3_review"]["media_id"] == master.id


# ── una copia scaduta non si offre piu' (correzione 2026-09-28) ─────────────


def test_an_expired_copy_is_not_offered(logged_client, db_session):
    """Con `download`, il browser salvava il messaggio d'errore come se fosse

    la copia: l'autore vedeva scaricarsi un "export.json".
    """
    from datetime import UTC, datetime, timedelta

    from app.models import Asset, AssetKind, AssetState, Campaign, GenerationJob, Track
    from app.services.generation import job_payload

    track = Track(title="Con copia scaduta", catalog={})
    db_session.add(track)
    db_session.flush()
    campaign = Campaign(track_id=track.id, name="Materiali")
    db_session.add(campaign)
    db_session.flush()
    asset = Asset(
        track_id=track.id,
        original_filename="copia.mp3",
        content_type="audio/mpeg",
        size_bytes=10,
        sha256="x" * 64,
        kind=AssetKind.DERIVED,
        state=AssetState.PURGED,
        expires_at=datetime.now(UTC) - timedelta(hours=1),
    )
    db_session.add(asset)
    db_session.flush()
    job = GenerationJob(
        campaign_id=campaign.id,
        kind="mp3_export",
        key="k",
        attempt=1,
        state="succeeded",
        payload={},
        output_id=asset.id,
    )
    db_session.add(job)
    db_session.commit()

    assert job_payload(job)["output_available"] is False

    page = logged_client.get(f"/brani/{track.id}").text
    assert f"/api/assets/{asset.id}/export" not in page
    assert "scaduta" in page


def test_a_live_copy_is_still_offered(logged_client, db_session, archive_env):
    from datetime import UTC, datetime, timedelta

    from app.models import Asset, AssetKind, AssetState, Campaign, GenerationJob, Track
    from app.services.generation import job_payload

    track = Track(title="Con copia viva", catalog={})
    db_session.add(track)
    db_session.flush()
    campaign = Campaign(track_id=track.id, name="Materiali")
    db_session.add(campaign)
    db_session.flush()
    path = archive_env / "viva.mp3"
    path.write_bytes(b"\x00" * 32)
    asset = Asset(
        track_id=track.id,
        original_filename="viva.mp3",
        content_type="audio/mpeg",
        size_bytes=32,
        sha256="y" * 64,
        kind=AssetKind.DERIVED,
        state=AssetState.UPLOADED,
        storage_path=str(path),
        expires_at=datetime.now(UTC) + timedelta(hours=6),
    )
    db_session.add(asset)
    db_session.flush()
    job = GenerationJob(
        campaign_id=campaign.id,
        kind="mp3_export",
        key="k2",
        attempt=1,
        state="succeeded",
        payload={},
        output_id=asset.id,
    )
    db_session.add(job)
    db_session.commit()
    assert job_payload(job)["output_available"] is True


def test_the_promo_video_reloads_after_queueing():
    """Cambiare la sola ancora non rilegge la pagina: la lavorazione restava

    fuori dall'elenco e l'avanzamento non partiva.
    """
    from pathlib import Path

    script = Path("app/static/catalog.js").read_text()
    # Dal punto in cui accoda fino alla fine del gestore.
    block = script.split("/promo-video`", 1)[1].split("const generatedPlayers", 1)[0]
    assert "location.reload()" in block
    assert "location.assign(" not in block


# WAV temporaneo per tastiere: stesso vault e pipeline, senza tag o cover.
def test_real_keyboard_export_and_expiry(
    db_engine, archive_env, cover_bytes, monkeypatch
):
    import hashlib
    import json
    from datetime import timedelta

    from app.db import Base
    from app.models import AssetState, User
    from app.services import generation as g
    from app.workers import tasks

    source_path = archive_env / "source-48k.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s24le",
            "-metadata",
            "comment=made with suno",
            str(source_path),
        ],
        check=True,
    )
    source_bytes = source_path.read_bytes()
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    assert db_engine.url.database == get_settings().db_name_test
    monkeypatch.setattr(tasks, "SessionLocal", factory)
    try:
        with factory() as session:
            account = User(email="keyboard@example.test", password_hash="unused")
            session.add(account)
            session.flush()
            track, master = _prepare(session, account, source_bytes, cover_bytes)
            job = mp3_export.enqueue_keyboard(session, master, account.id)
            session.commit()
            job_id, master_id, user_id = job.id, master.id, account.id
            assert mp3_export.enqueue_keyboard(session, master, account.id).id == job_id
            session.commit()
        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            asset = session.get(Asset, job.output_id)
            path = Path(asset.storage_path)
            assert asset.content_type == "audio/wav"
            assert asset.original_filename == "Sergio Casizzone - Preludio 3-tastiere.wav"
            assert asset.expires_at <= g.now() + timedelta(
                hours=get_settings().sp_mp3_export_ttl_hours
            )
            probe = json.loads(
                subprocess.run(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_format",
                        "-show_streams",
                        "-of",
                        "json",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
            )
            audio = probe["streams"][0]
            assert len(probe["streams"]) == 1
            assert audio["codec_name"] == "pcm_s16le"
            assert audio["sample_rate"] == "44100"
            assert audio["channels"] == 2 and audio["bits_per_sample"] == 16
            assert not probe["format"].get("tags") and not audio.get("tags")
            with wave.open(str(path)) as wav:
                assert wav.getframerate() == 44100 and wav.getsampwidth() == 2
                assert (
                    wav.getnchannels() == 2 and abs(wav.getnframes() / 44100 - 3) < 0.01
                )
            master = session.get(TrackMedia, master_id)
            assert (
                hashlib.sha256(archive.media_path(master).read_bytes()).hexdigest()
                == master.sha256
            )
            assert archive.media_path(master).read_bytes() == source_bytes
            assert (
                session.query(TrackMedia).filter_by(track_id=master.track_id).count() == 2
            )
            assert mp3_export.enqueue_keyboard(session, master, user_id).id == job_id
            asset.expires_at = g.now() - timedelta(seconds=1)
            asset_id = asset.id
            session.commit()
        tasks.sweep_vault()
        assert not path.exists()
        with factory() as session:
            assert session.get(Asset, asset_id).state == AssetState.PURGED
            master = session.get(TrackMedia, master_id)
            regenerated = mp3_export.enqueue_keyboard(session, master, user_id)
            assert regenerated.id != job_id and regenerated.attempt == 2
            assert archive.available(master)
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_keyboard_route_and_selected_source(
    logged_client, db_session, user, archive_env, wav_bytes, cover_bytes
):
    track, master = _prepare(db_session, user, wav_bytes, cover_bytes)
    url = f"/api/catalog/media/{master.id}/keyboard-wav"
    assert logged_client.post(url).status_code == 400
    response = logged_client.post(url, json={}, headers=headers(logged_client))
    assert response.status_code == 200 and response.json()["kind"] == "keyboard_export"
    page = logged_client.get(f"/brani/{track.id}").text
    assert (
        page.index('data-section="audio-mp3"')
        < page.index('data-section="audio-keyboards"')
        < page.index('data-section="audio-style"')
    )
    panel = page.split('id="audio-keyboards"', 1)[1].split("</section>", 1)[0]
    assert "Avanzamento WAV per tastiere" in panel and "data-keyboard-generate" in panel
    assert 'class="keyboard-format">PCM · 44,1 kHz · 16 bit · stereo</span>' in panel
    assert "Copia WAV del master attivo" not in panel and "Senza tag" not in panel
    assert 'aria-label="Generazione in corso"' in panel and "<svg" in panel
    newer = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "new.wav"
    )
    track.selected_master_media_id = newer.id
    db_session.commit()
    assert logged_client.post(url, headers=headers(logged_client)).status_code == 409
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["keyboard_review"]["media_id"] == newer.id
    assert all(
        track.title in row["download_filename"]
        for row in detail["media"]
        if row["role"] == "master"
    )
