"""SIP-0022: real media, pinned deliveries, explicit identifiers and private archive."""

import hashlib
import html
import io
import json
import random
import struct
import subprocess
import wave
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.api.catalog import ReleaseIn, save_release
from app.config import get_settings
from app.models import (
    ArtistProfile,
    Asset,
    AssetKind,
    AssetState,
    CatalogIdentifier,
    DistributionPackage,
    Release,
    Track,
    TrackCollection,
    TrackCollectionItem,
)
from app.services import cover_adapt, loudness, store_links
from app.services import distribution as d
from app.services import generation as g
from app.services import track_archive as archive
from app.services.derivative_origin import local_time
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
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x00\x00" * 44100 * 4)
    return out.getvalue()


@pytest.fixture
def wav_bytes_8bit():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(1)
        wav.setframerate(44100)
        wav.writeframes(b"\x80\x80" * 44100 * 4)
    return out.getvalue()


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


@pytest.fixture
def track(db_session):
    track = Track(
        title="Brano in preparazione",
        catalog=d.Catalog(
            artist="Interprete",
            language="Italiano",
            explicit=False,
            instrumental=False,
            has_featured=False,
            composition_type="original",
            previously_released=False,
            artist_profile_existing=False,
            rights_confirmed=True,
            credits=[d.Credit(name="Autore diverso", role="composer")],
        ).model_dump(),
    )
    db_session.add(track)
    db_session.commit()
    return track


@pytest.fixture
def prepared(db_session, user, track, archive_env, wav_bytes, cover_bytes):
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "../master.wav"
    )
    cover = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(cover_bytes), "cover.jpg"
    )
    release_id = save_release(
        db_session,
        Release(),
        ReleaseIn(
            title="Singolo",
            data=d.ReleaseData(
                artist="Interprete",
                language="Italiano",
                genre="Pop",
                cover_media_id=cover.id,
            ),
            tracks=[{"track_id": track.id, "position": 1}],
        ),
    )["id"]
    return db_session.get(Release, release_id), master, cover


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_draft_without_codes_and_dossier(logged_client, track, archive_env):
    page = logged_client.get(f"/brani/{track.id}")
    assert page.status_code == 200
    assert "Autore diverso" in page.text
    assert "Carica l’originale" in page.text
    assert 'class="studio-technical"' not in page.text
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["identifiers"] == []
    assert detail["releases"] == []
    assert detail["field_matrix"]["version"] == "distrokid-manual-2026-09-15-v3"
    assert detail["tab_status"]["dati"] == {"code": "ready", "label": "Pronto"}
    assert 'class="dossier-mobile-nav"' in page.text
    assert "data-single-track-id=" in page.text
    assert "Solo anagrafica" not in page.text
    assert 'data-goto-tab="release-data"' in page.text
    assert "Prepara singolo" in page.text
    assert 'id="release-members"' in page.text
    assert "Brani, uno per riga" not in page.text


def test_catalog_update_rejects_stale_revision(logged_client, track, archive_env):
    """SIP-0026: a save based on a superseded revision must not silently win."""
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    revision = detail["track"]["catalog_revision"]
    assert revision == 0

    payload = {**track.catalog, "expected_revision": revision, "artist": "Nuovo nome"}
    ok = logged_client.put(
        f"/api/catalog/tracks/{track.id}", json=payload, headers=headers(logged_client)
    )
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "revision": 1}

    stale = logged_client.put(
        f"/api/catalog/tracks/{track.id}", json=payload, headers=headers(logged_client)
    )
    assert stale.status_code == 409

    payload["expected_revision"] = 1
    retried = logged_client.put(
        f"/api/catalog/tracks/{track.id}", json=payload, headers=headers(logged_client)
    )
    assert retried.status_code == 200
    assert retried.json() == {"ok": True, "revision": 2}


def test_brano_and_crediti_saves_do_not_clobber_each_other(
    logged_client, track, archive_env
):
    """SIP-0026: partial saves per tab, absent fields must stay untouched."""
    brano = logged_client.put(
        f"/api/catalog/tracks/{track.id}/brano",
        json={"artist": "Nuovo nome", "title": "Nuovo titolo", "expected_revision": 0},
        headers=headers(logged_client),
    )
    assert brano.status_code == 200
    assert brano.json() == {"ok": True, "revision": 1}

    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    catalog = detail["track"]["catalog"]
    assert catalog["artist"] == "Nuovo nome"
    assert catalog["rights_confirmed"] is True  # untouched: not part of BranoIn
    assert catalog["composition_type"] == "original"  # absent field is untouched
    assert catalog["credits"] == [
        {
            "name": "Autore diverso",
            "role": "composer",
            "share": None,
            "dem_share": None,
            "drm_share": None,
        }
    ]

    stale = logged_client.put(
        f"/api/catalog/tracks/{track.id}/brano",
        json={"artist": "Ignorato", "title": "Vecchio titolo", "expected_revision": 0},
        headers=headers(logged_client),
    )
    assert stale.status_code == 409

    crediti = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={
            "composition_type": "cover",
            "cover_original_artist": "Altra band",
            "credits": [{"name": "Nuovo autore", "role": "lyricist"}],
            "rights_confirmed": False,
            "expected_revision": 1,
        },
        headers=headers(logged_client),
    )
    assert crediti.status_code == 200
    assert crediti.json() == {"ok": True, "revision": 2}

    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    catalog = detail["track"]["catalog"]
    assert detail["track"]["title"] == "Nuovo titolo"
    assert catalog["composition_type"] == "cover"
    assert catalog["cover_original_artist"] == "Altra band"
    assert catalog["artist"] == "Nuovo nome"  # untouched: not part of CreditiIn
    assert catalog["rights_confirmed"] is False
    assert catalog["credits"] == [
        {
            "name": "Nuovo autore",
            "role": "lyricist",
            "share": None,
            "dem_share": None,
            "drm_share": None,
        }
    ]


def test_artist_profile_is_reusable_and_selected_by_track(
    logged_client, track, db_session, archive_env
):
    created = logged_client.post(
        "/api/catalog/artists",
        json={
            "name": "Artista Canonico",
            "existing_on_stores": True,
            "links": {
                "spotify": "https://open.spotify.com/artist/abc",
                "youtube": "https://www.youtube.com/@artist",
                "itunes": "https://itunes.apple.com/artist/123",
                "apple_music": "https://music.apple.com/artist/abc",
            },
            "notes": "Profilo principale",
        },
        headers=headers(logged_client),
    )
    assert created.status_code == 200
    profile_id = created.json()["id"]
    profile = db_session.get(ArtistProfile, profile_id)
    assert profile.links["youtube"] == "https://www.youtube.com/@artist"
    assert profile.links["itunes"] == "https://itunes.apple.com/artist/123"
    duplicate = logged_client.post(
        "/api/catalog/artists",
        json={"name": "  artista canonico  ", "links": {}},
        headers=headers(logged_client),
    )
    assert duplicate.status_code == 409

    selected = logged_client.put(
        f"/api/catalog/tracks/{track.id}/brano",
        json={"artist_profile_id": profile_id, "expected_revision": 0},
        headers=headers(logged_client),
    )
    assert selected.status_code == 200
    db_session.refresh(track)
    assert track.artist_profile_id == profile_id
    assert track.catalog["artist"] == "Artista Canonico"
    assert track.catalog["spotify_artist_url"].endswith("/artist/abc")

    changed = logged_client.put(
        f"/api/catalog/artists/{profile_id}",
        json={
            "name": "Artista Aggiornato",
            "existing_on_stores": False,
            "links": {},
            "notes": "",
        },
        headers=headers(logged_client),
    )
    assert changed.status_code == 200
    db_session.refresh(track)
    assert track.catalog["artist"] == "Artista Aggiornato"
    assert track.catalog_revision == 2
    assert (
        logged_client.delete(
            f"/api/catalog/artists/{profile_id}", headers=headers(logged_client)
        ).status_code
        == 409
    )

    unselected = logged_client.put(
        f"/api/catalog/tracks/{track.id}/brano",
        json={"artist_profile_id": None, "expected_revision": 2},
        headers=headers(logged_client),
    )
    assert unselected.status_code == 200
    assert (
        logged_client.delete(
            f"/api/catalog/artists/{profile_id}", headers=headers(logged_client)
        ).status_code
        == 200
    )
    assert db_session.get(ArtistProfile, profile_id) is None


@pytest.mark.parametrize(
    ("platform", "url"),
    [
        ("spotify", "https://open.spotify.com/user/example"),
        ("spotify", "https://open.spotify.com.invalid/artist/example"),
        ("apple_music", "https://open.spotify.com/artist/example"),
        ("youtube", "https://www.youtube.com/user/example"),
        ("spotify", "https://open.spotify.com/artist/../user/example"),
        ("website", "https://[invalid"),
    ],
)
def test_invalid_artist_destination(logged_client, platform, url):
    result = logged_client.post(
        "/api/catalog/artists",
        json={"name": "Invalid profile", "links": {platform: url}},
        headers=headers(logged_client),
    )
    assert result.status_code == 409


def test_artist_platforms_and_duplicate_website(logged_client):
    links = {
        "spotify": "https://open.spotify.com/intl-it/artist/abc?si=123",
        "youtube_music": "https://music.youtube.com/channel/UCabc",
        "amazon_music": "https://music.amazon.it/artists/ABC/name",
        "apple_music": "https://music.apple.com/it/artist/name/123",
        "deezer": "https://www.deezer.com/it/artist/123",
        "tidal": "https://tidal.com/browse/artist/123",
        "website": "https://example.org/",
    }
    created = logged_client.post(
        "/api/catalog/artists",
        json={"name": "Artist", "links": links},
        headers=headers(logged_client),
    )
    assert created.status_code == 200
    links["website"] = links["spotify"]
    changed = logged_client.put(
        f"/api/catalog/artists/{created.json()['id']}",
        json={"name": "Artist", "links": links},
        headers=headers(logged_client),
    )
    assert changed.status_code == 409


def test_artist_profiles_page_and_link_validation(logged_client, track, archive_env):
    # L'elenco e' un elenco: il modulo sta nella sua pagina (SIP-0053).
    page = logged_client.get("/artisti")
    assert page.status_code == 200
    assert "data-artist-form" not in page.text
    assert 'href="/artisti/nuovo"' in page.text

    form = logged_client.get("/artisti/nuovo")
    assert form.status_code == 200
    assert "data-artist-form" in form.text
    assert 'name="link_spotify"' in form.text

    invalid = logged_client.post(
        "/api/catalog/artists",
        json={
            "name": "Link insicuro",
            "links": {"spotify": "http://open.spotify.com/artist/test"},
        },
        headers=headers(logged_client),
    )
    assert invalid.status_code == 409


def test_working_playlist_crud_order_and_revision(
    logged_client, db_session, track, archive_env
):
    second = Track(title="Secondo brano", catalog={"artist": "Interprete"})
    db_session.add(second)
    db_session.commit()

    created = logged_client.post(
        "/api/catalog/collections",
        headers=headers(logged_client),
        json={"title": "Prove live", "description": "Ordine del concerto"},
    )
    assert created.status_code == 200
    collection_id = created.json()["id"]
    assert created.json()["tracks"] == []

    updated = logged_client.put(
        f"/api/catalog/collections/{collection_id}",
        headers=headers(logged_client),
        json={
            "title": "Prove live",
            "description": "Ordine definitivo",
            "track_ids": [second.id, track.id],
            "expected_revision": 0,
        },
    )
    assert updated.status_code == 200
    assert [row["id"] for row in updated.json()["tracks"]] == [second.id, track.id]
    assert updated.json()["revision"] == 1
    positions = list(
        db_session.scalars(
            select(TrackCollectionItem)
            .where(TrackCollectionItem.collection_id == collection_id)
            .order_by(TrackCollectionItem.position)
        )
    )
    assert [(row.track_id, row.position) for row in positions] == [
        (second.id, 1),
        (track.id, 2),
    ]

    stale = logged_client.put(
        f"/api/catalog/collections/{collection_id}",
        headers=headers(logged_client),
        json={"title": "Vecchio", "track_ids": [], "expected_revision": 0},
    )
    assert stale.status_code == 409
    # L'elenco e' un elenco: il modulo sta nella sua pagina (SIP-0057).
    page = logged_client.get("/raccolte")
    assert page.status_code == 200
    assert "Prove live" in page.text
    assert "data-collection-form" not in page.text
    assert 'href="/raccolte/nuova"' in page.text

    form = logged_client.get("/raccolte/nuova")
    assert form.status_code == 200
    assert "data-collection-form" in form.text


def test_playlist_conversion_preserves_source_and_delete_keeps_tracks(
    logged_client, db_session, track, archive_env
):
    collection = TrackCollection(title="Scaletta album")
    db_session.add(collection)
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=collection.id, track_id=track.id, position=1)
    )
    db_session.commit()

    converted = logged_client.post(
        f"/api/catalog/collections/{collection.id}/release",
        headers=headers(logged_client),
        json={"kind": "album"},
    )
    assert converted.status_code == 200
    release = db_session.get(Release, converted.json()["id"])
    assert release.title == "Scaletta album" and release.kind == "album"
    assert db_session.get(TrackCollection, collection.id) is not None

    deleted = logged_client.delete(
        f"/api/catalog/collections/{collection.id}", headers=headers(logged_client)
    )
    assert deleted.status_code == 200
    assert db_session.get(Track, track.id) is not None


def test_playlist_rejects_duplicate_tracks_and_unrelated_cover(
    logged_client, db_session, track, user, archive_env, cover_bytes
):
    other = Track(title="Altro", catalog={})
    db_session.add(other)
    db_session.commit()
    cover = archive.store(
        db_session, other.id, user.id, "cover", io.BytesIO(cover_bytes), "cover.jpg"
    )
    db_session.commit()

    duplicate = logged_client.post(
        "/api/catalog/collections",
        headers=headers(logged_client),
        json={"title": "Duplicata", "track_ids": [track.id, track.id]},
    )
    assert duplicate.status_code == 409
    unrelated = logged_client.post(
        "/api/catalog/collections",
        headers=headers(logged_client),
        json={
            "title": "Cover errata",
            "track_ids": [track.id],
            "cover_media_id": cover.id,
        },
    )
    assert unrelated.status_code == 409


def test_dossier_warns_for_high_true_peak(prepared, db_session, logged_client):
    from app.models import MasterLoudnessAnalysis

    _, master, _ = prepared
    profile = loudness.profile()

    def analysis(integrated, peak):
        return MasterLoudnessAnalysis(
            key=loudness.analysis_key(master),
            media_id=master.id,
            profile=profile["id"],
            target_lufs=profile["target_lufs"],
            true_peak_ceiling_dbtp=profile["true_peak_ceiling_dbtp"],
            integrated_lufs=integrated,
            true_peak_dbtp=peak,
            lra_lu=5.6,
            threshold_lufs=-25.0,
            target_offset_db=0.0,
            loudness_status="piu_basso",
            peak_status=(
                "oltre_soglia"
                if peak > profile["true_peak_ceiling_dbtp"]
                else "entro_soglia"
            ),
            measured={},
        )

    # Sorgente che sfora: -15,13 LUFS con true peak a +0,28, il caso misurato.
    row = analysis(-15.13, 0.28)
    db_session.add(row)
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert "solo volume, nessun cambio timbrico" not in body.lower()
    assert "True peak oltre soglia" in body

    # Sorgente con margine: lo stesso guadagno resta costante.
    db_session.delete(row)
    db_session.add(analysis(-15.13, -4.0))
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert "True peak -4.00 dBTP" in body
    assert "True peak oltre soglia" not in body


def test_dossier_shows_analysis_step_without_repeating_the_chain(prepared, logged_client):
    _, master, _ = prepared
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert 'class="audio-chain"' not in body
    assert "2 · Analisi" in body
    assert "Originale · v1" in body
    assert "Analisi non ancora disponibile" in body


def test_dossier_shows_peak_marks_with_measurement(prepared, db_session, logged_client):
    from app.models import MasterLoudnessAnalysis

    _, master, _ = prepared
    profile = loudness.profile()
    db_session.add(
        MasterLoudnessAnalysis(
            key=loudness.analysis_key(master),
            media_id=master.id,
            profile=profile["id"],
            target_lufs=profile["target_lufs"],
            true_peak_ceiling_dbtp=profile["true_peak_ceiling_dbtp"],
            integrated_lufs=-15.13,
            true_peak_dbtp=0.28,
            lra_lu=5.6,
            threshold_lufs=-25.0,
            target_offset_db=0.0,
            loudness_status="piu_basso",
            peak_status="entro_soglia",
            measured={},
        )
    )
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert "True peak 0.28 dBTP" in body
    assert f"Master attivo da confermare · v{master.version} · Da correggere" in body
    assert 'aria-controls="file" title="Da correggere"' in body
    assert f'data-peak-panel="{master.id}"' in body
    assert "chain-loop" not in body


def test_dossier_compares_original_and_master_automatically(
    prepared, db_session, logged_client, user, wav_bytes
):
    """Il confronto utile e' con la sorgente, quindi parte gia' scelta.

    Una versione che dichiara da dove nasce non deve farsi cercare nel menu: il
    profilo di banda si legge contro la propria sorgente, non contro un file a
    caso dello stesso brano.
    """
    _, master, _ = prepared
    derived = archive.store(
        db_session,
        master.track_id,
        user.id,
        "master",
        io.BytesIO(wav_bytes),
        "derivato.wav",
    )
    derived.source_media_id = master.id
    db_session.commit()
    page = logged_client.get(f"/brani/{master.track_id}")
    assert page.status_code == 200
    body = page.text
    assert f'data-spectrum="{derived.id}"' in body
    assert f'data-technical-version="{derived.id}" hidden' not in body
    assert f'data-technical-version="{master.id}" hidden' in body
    assert f'aria-controls="technical-{derived.id}" checked' in body
    header = body.split('id="media-form"', 1)[1].split("</form>", 1)[0]
    assert "<strong>derivato.wav</strong>" in header
    assert f"Master attivo · v{derived.version}" in header
    assert "Duration" not in header and "Active master awaiting confirmation" not in body
    assert "data-spectrum-compare" not in body
    for current, peer in ((master, derived), (derived, master)):
        assert (
            f'data-spectrum="{current.id}" data-spectrum-reference="{peer.id}"' in body
        )
    assert body.count('class="studio-format"') == 2

    archive.select_master(db_session, master, user.id)
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert f"Master definitivo · v{master.version} · Da misurare" in body
    assert f'aria-controls="technical-{master.id}" checked' in body
    assert f'data-technical-version="{derived.id}" hidden' in body
    assert f"Master definitivo · v{derived.version}" not in body
    header = body.split('id="media-form"', 1)[1].split("</form>", 1)[0]
    assert f"<strong>{master.original_filename}</strong>" in header
    assert f"Master attivo · v{master.version}" in header


def test_browser_not_found_keeps_api_and_asset_errors_machine_readable(client):
    headers = {"Accept": "text/html"}
    response = client.get("/missing/%3Cscript%3E", headers=headers)
    assert response.status_code == 404
    assert "Pagina non trovata" in response.text
    assert 'href="/"' in response.text
    assert "<script" not in response.text
    fetch = client.get("/missing", headers={**headers, "Sec-Fetch-Mode": "cors"})
    assert fetch.status_code == 404 and fetch.json()["detail"]
    for url in ("/api/missing", "/static/missing.js"):
        response = client.get(url, headers=headers)
        assert response.status_code == 404
        assert response.json()["detail"]
    assert client.get("/missing", headers={"Accept": "application/json"}).json()


def test_missing_track_page_does_not_expose_details(logged_client):
    response = logged_client.get("/brani/999999", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert "Pagina non trovata" in response.text
    assert "999999" not in response.text


def test_capacity_used_is_json_safe_int_not_decimal(prepared, db_session, logged_client):
    """SUM(bigint) is Postgres NUMERIC/Decimal: dossier `tojson` needs a plain int."""
    used = archive.capacity(db_session)["used"]
    assert type(used) is int
    _, master, _ = prepared
    page = logged_client.get(f"/brani/{master.track_id}")
    assert page.status_code == 200


def test_dossier_serializes_original_release_date(
    prepared, track, db_session, logged_client
):
    track.catalog = {
        **track.catalog,
        "previously_released": True,
        "original_release_date": "2020-01-02",
    }
    db_session.commit()

    page = logged_client.get(f"/brani/{track.id}")

    assert page.status_code == 200
    assert '"original_release_date": "2020-01-02"' in page.text


def test_master_persistent_versioned_and_exact_bytes(
    prepared, db_session, user, wav_bytes
):
    _, master, _ = prepared
    path = archive.media_path(master)
    assert path.read_bytes() == wav_bytes
    assert master.sha256 == hashlib.sha256(wav_bytes).hexdigest()
    assert master.original_filename == "master.wav"
    assert master.content_type == "audio/wav"
    assert not hasattr(master, "expires_at")
    newer = archive.store(
        db_session, master.track_id, user.id, "master", io.BytesIO(wav_bytes), "new.wav"
    )
    assert newer.version == 2 and path.is_file()


@pytest.mark.parametrize("role", ["master", "cover", "photo", "canvas", "video"])
def test_invalid_media_rejected_and_clean(db_session, user, track, archive_env, role):
    with pytest.raises(archive.ArchiveError):
        archive.store(
            db_session,
            track.id,
            user.id,
            role,
            io.BytesIO(b"<script>fake media</script>"),
            "valid.wav",
        )
    assert not list((archive_env / "vault" / ".staging").iterdir())
    assert not list((archive_env / "archive").glob("*"))


def test_limit_cleans_upload(db_session, user, track, archive_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_track_master_max_upload_mb", 1)
    with pytest.raises(archive.ArchiveError, match="limite"):
        archive.store(
            db_session,
            track.id,
            user.id,
            "master",
            io.BytesIO(b"x" * 1048577),
            "large.wav",
        )
    assert not list((archive_env / "vault" / ".staging").iterdir())


def test_capacity_limit(prepared, db_session, user, wav_bytes, monkeypatch):
    _, master, _ = prepared
    monkeypatch.setattr(archive, "capacity", lambda session: {"used": 100, "limit": 100})
    with pytest.raises(archive.ArchiveError, match="Spazio"):
        archive.store(
            db_session,
            master.track_id,
            user.id,
            "master",
            io.BytesIO(wav_bytes),
            "another.wav",
        )
    assert archive.available(master)


def test_apple_credits_use_rights_labels(prepared, db_session):
    release, _, _ = prepared
    release.data = {**release.data, "stores": ["Apple Music"]}
    missing = d.snapshot(db_session, release)["missing_delivery"]
    assert any("«Interprete» in Diritti" in item for item in missing)
    assert any("«Produttore» in Diritti" in item for item in missing)


def test_readiness_delivery_canvas_separate(prepared, db_session):
    release, _, _ = prepared
    snapshot = d.snapshot(db_session, release)
    assert snapshot["delivery_ready"] is True
    assert snapshot["materials_ready"] is False
    track = db_session.get(Track, snapshot["tracks"][0]["id"])
    track.catalog = {
        **track.catalog,
        "canvas_skip_reason": "Visual in preparazione separata",
    }
    db_session.flush()
    assert d.snapshot(db_session, release)["materials_ready"] is True


def test_conditional_delivery_fields_are_required_then_sanitized(prepared, db_session):
    release, _, _ = prepared
    track = db_session.get(Track, d.snapshot(db_session, release)["tracks"][0]["id"])
    track.catalog = {
        **track.catalog,
        "composition_type": "cover",
        "cover_original_artist": "",
        "cover_original_title": "",
        "cover_license_confirmed": False,
    }
    db_session.flush()
    missing = d.snapshot(db_session, release)["missing_delivery"]
    assert any("cover_original_artist" in item for item in missing)
    assert any("confermare percorso licenza cover" in item for item in missing)

    track.catalog = {
        **track.catalog,
        "composition_type": "original",
        "cover_original_artist": "Dato storico",
        "cover_original_title": "Dato storico",
        "cover_license_confirmed": True,
        "featured": "Featuring storico",
        "original_release_date": "2020-01-01",
        "spotify_artist_url": "https://open.spotify.com/artist/storico",
    }
    db_session.flush()
    snapshot = d.snapshot(db_session, release)
    exported = snapshot["tracks"][0]["catalog"]
    assert snapshot["delivery_ready"] is True
    assert exported["featured"] == ""
    assert exported["cover_original_artist"] == ""
    assert exported["cover_license_confirmed"] is False
    assert exported["original_release_date"] is None
    assert exported["spotify_artist_url"] == ""
    assert track.catalog["cover_original_artist"] == "Dato storico"


def test_package_pins_versions_and_requires_current_approval(
    prepared, db_session, user, wav_bytes
):
    release, master, _ = prepared
    package = d.preview(db_session, release)
    with pytest.raises(archive.ArchiveError, match="Approvare"):
        d.export_zip(db_session, package)
    archive.store(
        db_session, master.track_id, user.id, "master", io.BytesIO(wav_bytes), "new.wav"
    )
    with pytest.raises(archive.ArchiveError, match="Dati cambiati"):
        d.approve(db_session, package, package.digest, user.id)
    newer = d.preview(db_session, release)
    assert newer.version == package.version + 1
    assert package.manifest["files"][1]["media_id"] == master.id
    d.approve(db_session, newer, newer.digest, user.id)
    with d.export_zip(db_session, newer) as stream, zipfile.ZipFile(stream) as zipped:
        manifest = json.loads(zipped.read("manifest.json"))
        for entry in manifest["files"]:
            assert (
                hashlib.sha256(zipped.read(entry["name"])).hexdigest() == entry["sha256"]
            )
        assert not any(".." in name for name in zipped.namelist())


def test_delete_invalidates_package_preserves_metadata(prepared, db_session, user):
    release, master, _ = prepared
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    assert package.id in archive.dependencies(db_session, master)["packages"]
    archive.delete(db_session, master, user.id)
    db_session.flush()
    with pytest.raises(archive.ArchiveError, match="non ricostruibile"):
        d.export_zip(db_session, package)
    assert master.sha256 and package.manifest and not master.storage_path


def test_deleted_latest_does_not_select_older_master(
    prepared, db_session, user, wav_bytes
):
    release, master, _ = prepared
    newer = archive.store(
        db_session, master.track_id, user.id, "master", io.BytesIO(wav_bytes), "new.wav"
    )
    archive.delete(db_session, newer, user.id)
    db_session.flush()
    assert archive.available(master)
    assert not d.snapshot(db_session, release)["delivery_ready"]


def test_auth_csrf_and_download(logged_client, client, prepared, db_session, wav_bytes):
    _, master, _ = prepared
    assert (
        logged_client.request(
            "DELETE", f"/api/catalog/media/{master.id}", json={"confirm": True}
        ).status_code
        == 400
    )
    response = logged_client.get(f"/api/catalog/media/{master.id}/download")
    assert response.content == wav_bytes
    assert response.headers["cache-control"] == "private, no-store"
    client.cookies.clear()
    assert client.get(f"/api/catalog/media/{master.id}/download").status_code == 401


def test_cover_thumbnail_is_small_and_never_serves_the_master(
    logged_client, client, prepared, tmp_path, monkeypatch
):
    """Le griglie ricevono una miniatura, non la copertina di consegna."""
    monkeypatch.setattr(get_settings(), "sp_artwork_path", str(tmp_path / "artwork"))
    _, master, cover = prepared

    full = logged_client.get(f"/api/catalog/media/{cover.id}/download")
    thumb = logged_client.get(f"/api/catalog/media/{cover.id}/thumbnail")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    assert len(thumb.content) < len(full.content)

    # Un master non e' una immagine: non esce da qui in nessun caso.
    assert (
        logged_client.get(f"/api/catalog/media/{master.id}/thumbnail").status_code == 404
    )
    client.cookies.clear()
    assert client.get(f"/api/catalog/media/{cover.id}/thumbnail").status_code == 401


def test_private_master_preview_supports_seek_ranges(
    logged_client, client, prepared, wav_bytes
):
    _, master, cover = prepared
    url = f"/api/catalog/media/{master.id}/preview"
    full = logged_client.get(url)
    assert full.status_code == 200 and full.content == wav_bytes
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["cache-control"] == "private, no-store"
    partial = logged_client.get(url, headers={"Range": "bytes=32-95"})
    assert partial.status_code == 206
    assert partial.content == wav_bytes[32:96]
    assert partial.headers["content-range"] == f"bytes 32-95/{len(wav_bytes)}"
    suffix = logged_client.get(url, headers={"Range": "bytes=-40"})
    assert suffix.status_code == 206 and suffix.content == wav_bytes[-40:]
    invalid = logged_client.get(url, headers={"Range": "bytes=999999999-"})
    assert invalid.status_code == 416
    assert logged_client.get(f"/api/catalog/media/{cover.id}/preview").status_code == 409
    client.cookies.clear()
    assert client.get(url).status_code == 401


@pytest.fixture
def canvas_media(db_session, user, track, archive_env):
    path = archive_env / "canvas.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=540x960:r=24",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    canvas_media = archive.store(
        db_session, track.id, user.id, "canvas", io.BytesIO(path.read_bytes()), "c.mp4"
    )
    db_session.commit()
    return canvas_media


def test_skip_excludes_existing_canvas_from_delivery(
    prepared, db_session, track, canvas_media
):
    release, _, _ = prepared
    assert any(f["role"] == "canvas" for f in d.snapshot(db_session, release)["files"])
    track.catalog = {**track.catalog, "canvas_skip_reason": "Senza Canvas"}
    db_session.flush()
    snapshot = d.snapshot(db_session, release)
    assert snapshot["materials_ready"]
    assert all(f["role"] != "canvas" for f in snapshot["files"])
    assert archive.available(canvas_media)


def test_video_preview_supports_seek_ranges(logged_client, canvas_media, archive_env):
    """`<video>` needs Range to seek/render a frame, unlike `/download` (attachment)."""
    path = archive_env / "canvas.mp4"
    url = f"/api/catalog/media/{canvas_media.id}/preview"
    full = logged_client.get(url)
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    body = full.content  # ranges refer to the clean export, not the tagged source
    assert b"Lavf" not in body
    assert archive.media_path(canvas_media).read_bytes() == path.read_bytes()
    partial = logged_client.get(url, headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206
    assert partial.content == body[:100]
    assert partial.headers["content-range"] == f"bytes 0-99/{len(body)}"


def test_private_waveform_returns_compact_predecoded_peaks(
    logged_client, client, prepared, db_session
):
    _, master, cover = prepared
    url = f"/api/catalog/media/{master.id}/waveform"
    response = logged_client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    payload = response.json()
    assert payload["duration"] == pytest.approx(4, abs=0.1)
    assert len(payload["data"]) == 1
    assert 2 <= len(payload["data"][0]) <= 4800
    assert all(-1 <= value <= 1 for value in payload["data"][0])
    assert logged_client.get(f"/api/catalog/media/{cover.id}/waveform").status_code == 409
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_private_spectrum_profiles_bandwidth_without_a_verdict(
    logged_client, client, prepared, db_session, user
):
    """Profilo di banda (SIP-0077): misura del contenuto, mai un giudizio.

    Il livello assoluto dipende dall'organico, quindi la risposta non porta
    nessuno stato di qualita' e nessuna previsione sulla resa lossless: solo i
    numeri e la curva, da confrontare fra file dello stesso brano.
    """
    _, master, cover = prepared
    track_id = master.track_id
    # Il master della fixture e' silenzio: una misura di banda non esiste su un
    # file muto, quindi serve contenuto vero. Rumore bianco: banda piena per
    # costruzione, nessun file di prova da portarsi dietro.
    noisy = io.BytesIO()
    with wave.open(noisy, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        samples = random.Random(7).choices(range(-8000, 8000), k=44100 * 4)
        wav.writeframes(b"".join(struct.pack("<h", value) for value in samples))
    measurable = archive.store(
        db_session,
        track_id,
        user.id,
        "master",
        io.BytesIO(noisy.getvalue()),
        "noise.wav",
    )
    db_session.commit()
    silent = logged_client.get(f"/api/catalog/media/{master.id}/spectrum")
    assert silent.status_code == 409
    url = f"/api/catalog/media/{measurable.id}/spectrum"
    response = logged_client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    payload = response.json()
    assert payload["status"] == "misurato"
    assert payload["nyquist_hz"] == payload["sample_rate"] / 2
    assert len(payload["bands"]) == 5
    assert payload["bands"][0]["from_hz"] == 0
    assert payload["bands"][-1]["to_hz"] == payload["nyquist_hz"]
    assert all(band["dbfs"] is None or band["dbfs"] <= 0 for band in payload["bands"])
    assert payload["curve"] and len(payload["curve"][0]) == 2
    # Nessun verdetto, nessun accenno a Spotify: solo la misura.
    assert "verdict" not in payload and "lossless" not in payload
    assert logged_client.get(f"/api/catalog/media/{cover.id}/spectrum").status_code == 409
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_dossier_offers_synchronized_source_normalized_comparison(
    logged_client, prepared, db_session, user, wav_bytes
):
    _, source, _ = prepared
    normalized = archive.store(
        db_session,
        source.track_id,
        user.id,
        "master",
        io.BytesIO(wav_bytes),
        "master-spotify-normalized.wav",
        source_media_id=source.id,
        select_for_delivery=False,
    )
    db_session.commit()
    page = logged_client.get(f"/brani/{source.track_id}")
    assert page.status_code == 200
    assert "Confronto originale / normalizzata" in page.text
    assert f"/api/catalog/media/{source.id}/preview" in page.text
    assert 'data-vue-island="audio-workbench"' in page.text
    detail = logged_client.get(f"/api/catalog/tracks/{source.track_id}").json()
    assert detail["audio_comparisons"] == [
        {
            "source": next(row for row in detail["media"] if row["id"] == source.id),
            "normalized": next(
                row for row in detail["media"] if row["id"] == normalized.id
            ),
            # Nessun GenerationJob a monte in questo test: l'origine non e'
            # tracciabile, quindi l'etichetta ricade sul default storico.
            "kind": "normalize",
        }
    ]
    assert detail["audio_studio"]["original"]["id"] == source.id
    assert detail["audio_studio"]["mastered"]["id"] == normalized.id


def test_master_analysis_and_selection_mutations_require_csrf_and_confirmation(
    logged_client, prepared, db_session, user, wav_bytes
):
    _, original, _ = prepared
    newer = archive.store(
        db_session,
        original.track_id,
        user.id,
        "master",
        io.BytesIO(wav_bytes),
        "candidate.wav",
    )
    db_session.commit()
    assert (
        logged_client.post(f"/api/catalog/media/{original.id}/loudness").status_code
        == 400
    )
    select_url = f"/api/catalog/media/{original.id}/select-master"
    assert logged_client.post(select_url, json={"confirm": True}).status_code == 400
    denied = logged_client.post(
        select_url, headers=headers(logged_client), json={"confirm": False}
    )
    assert denied.status_code == 422
    accepted = logged_client.post(
        select_url, headers=headers(logged_client), json={"confirm": True}
    )
    assert accepted.status_code == 200
    db_session.refresh(original)
    track = db_session.get(Track, original.track_id)
    assert track.selected_master_media_id == original.id
    assert newer.id != track.selected_master_media_id
    assert original.technical["confirmed_master_id"] == original.id


def test_lossless_indicator_and_remaster_container_endpoint(
    logged_client, db_session, user, track, archive_env, wav_bytes, wav_bytes_8bit
):
    eligible = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "16bit.wav"
    )
    below = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes_8bit), "8bit.wav"
    )
    db_session.commit()

    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    by_id = {m["id"]: m for m in detail["media"]}
    assert by_id[eligible.id]["lossless"]["status"] == "eleggibile"
    assert by_id[eligible.id]["container_remaster_eligible"] is False
    assert by_id[below.id]["lossless"]["status"] == "non_eleggibile"
    assert by_id[below.id]["lossless"]["bit_depth"] == 8
    assert by_id[below.id]["container_remaster_eligible"] is True

    url = f"/api/catalog/media/{below.id}/remaster-container"
    assert logged_client.post(url).status_code == 400  # missing CSRF

    not_eligible = logged_client.post(
        f"/api/catalog/media/{eligible.id}/remaster-container",
        headers=headers(logged_client),
        json={"confirm": True},
    )
    assert not_eligible.status_code == 409

    queued = logged_client.post(
        url, headers=headers(logged_client), json={"confirm": True}
    )
    assert queued.status_code == 200
    assert queued.json()["state"] == "queued"


def test_consent_required_for_delete(logged_client, prepared):
    _, master, _ = prepared
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/media/{master.id}",
        headers=headers(logged_client),
        json={"confirm": False},
    )
    assert response.status_code == 422
    assert archive.available(master)


def test_manual_delivery_and_published_are_distinct(
    logged_client, prepared, db_session, user
):
    release, master, _ = prepared
    h = headers(logged_client)
    assert (
        logged_client.post(
            f"/api/catalog/releases/{release.id}/state",
            headers=h,
            json={"state": "processing", "note": "Verifica"},
        ).status_code
        == 409
    )
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    db_session.commit()
    assert release.state == "ready"
    future = logged_client.post(
        f"/api/catalog/packages/{package.id}/submit",
        headers=h,
        json={
            "reference": "Receipt",
            "submitted_at": (g.now() + timedelta(days=1)).isoformat(),
        },
    )
    assert future.status_code == 422
    assert future.json()["detail"][0]["type"] == "future_delivery"
    data = {
        "reference": "Ricevuta reale inserita dall'autore",
        "submitted_at": (g.now() - timedelta(minutes=1)).isoformat(),
    }
    assert (
        logged_client.post(
            f"/api/catalog/packages/{package.id}/submit", headers=h, json=data
        ).status_code
        == 200
    )
    assert (
        logged_client.post(
            f"/api/catalog/packages/{package.id}/submit", headers=h, json=data
        ).status_code
        == 200
    )
    assert (
        logged_client.post(
            f"/api/catalog/packages/{package.id}/submit",
            headers=h,
            json={**data, "reference": "diversa"},
        ).status_code
        == 409
    )
    assert release.state == "submitted"
    page = logged_client.get(f"/brani/{master.track_id}").text
    expected = f"{data['reference']} · {local_time(data['submitted_at'])}"
    assert expected in html.unescape(page)
    assert (
        logged_client.post(
            f"/api/catalog/releases/{release.id}/state",
            headers=h,
            json={
                "state": "published",
                "note": "Verificato manualmente",
                "actual_date": "2026-09-08",
            },
        ).status_code
        == 200
    )
    assert release.state_source == "manual"


def test_reuse_track_in_album_with_order(prepared, db_session):
    release, master, _ = prepared
    second = Track(title="Altro brano")
    db_session.add(second)
    db_session.flush()
    album = save_release(
        db_session,
        Release(),
        ReleaseIn(
            title="Album",
            kind="album",
            tracks=[
                {"track_id": second.id, "position": 2},
                {"track_id": master.track_id, "position": 1},
            ],
        ),
    )
    snap = d.snapshot(db_session, db_session.get(Release, album["id"]))
    assert [t["id"] for t in snap["tracks"]] == [master.track_id, second.id]
    assert len(d.members(db_session, release)) == 1


def test_dossier_validates_only_the_active_release(logged_client, prepared, db_session):
    single, master, _ = prepared
    second = Track(title="Altro brano incompleto")
    db_session.add(second)
    db_session.flush()
    album_id = save_release(
        db_session,
        Release(),
        ReleaseIn(
            title="Album incompleto",
            kind="album",
            tracks=[
                {"track_id": master.track_id, "position": 1},
                {"track_id": second.id, "position": 2},
            ],
        ),
    )["id"]

    page = logged_client.get(f"/brani/{master.track_id}").text
    phase = page.split('id="release-package"', 1)[1].split(
        'id="release-review"', 1
    )[0]
    assert "Singolo" in phase
    # Missing items are grouped and named in words (SIP-0102).
    assert "Altro brano incompleto — " not in phase

    album_page = logged_client.get(f"/brani/{master.track_id}?release_id={album_id}").text
    album_phase = album_page.split('id="release-package"', 1)[1].split(
        'id="release-review"', 1
    )[0]
    assert "Album incompleto" in album_phase
    assert "Altro brano incompleto — " in album_phase
    assert 'class="check-rows delivery-checks"' in album_phase
    assert 'data-check="master" data-check-state="missing"' in album_phase
    assert f'value="{single.id}"' in album_page
    assert f'value="{album_id}" selected' in album_page


def test_approved_package_marks_delivery_ready(logged_client, prepared, db_session, user):
    release, master, _ = prepared
    before = logged_client.get(f"/brani/{master.track_id}").text
    assert "Consegna: da completare · Dati e file: completi" in before

    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    db_session.commit()

    after = logged_client.get(f"/brani/{master.track_id}").text
    assert f'aria-label="Scarica ZIP del pacchetto versione {package.version}"' in after
    assert f'#{release.id} {release.title}' not in after
    assert "Pacchetto #" not in after
    assert "Manifest tecnico" not in after
    assert '<pre class="manifest">' not in after
    assert f'data-package="{package.id}"' in after
    assert "Consegna: pronta · Dati e file: completi" in after
    assert 'tab-state-ready">Pronto' in after


def test_codes_are_saved_on_the_active_release(logged_client, prepared, db_session):
    single, master, _ = prepared
    album_id = save_release(
        db_session,
        Release(),
        ReleaseIn(
            title="Album codici",
            kind="album",
            tracks=[{"track_id": master.track_id, "position": 1}],
        ),
    )["id"]

    response = logged_client.put(
        f"/api/catalog/tracks/{master.track_id}/codici",
        headers=headers(logged_client),
        json={
            "release_id": album_id,
            "codes": [{"kind": "upc", "value": "882100748569"}],
        },
    )
    assert response.status_code == 200
    code = db_session.scalar(
        select(CatalogIdentifier).where(CatalogIdentifier.kind == "upc")
    )
    assert code.release_id == album_id
    assert code.release_id != single.id


def test_identifiers_review_conflicts_idempotence(db_session, track, user):
    first = d.propose_id(
        db_session, track.id, None, "isrc", "IT-ABC-26-00001", "catalogo.xlsx"
    )
    assert first.status == "proposed"
    assert (
        d.propose_id(db_session, track.id, None, "isrc", "ITABC2600001", "manuale").id
        == first.id
    )
    d.confirm_id(db_session, first, user.id, False)
    db_session.flush()
    second = d.propose_id(
        db_session, track.id, None, "isrc", "ITABC2600002", "correzione"
    )
    with pytest.raises(archive.ArchiveError, match="Conflitto"):
        d.confirm_id(db_session, second, user.id, False)
    d.confirm_id(db_session, second, user.id, True)
    assert first.status == "superseded" and second.status == "accepted"
    other = Track(title=track.title)
    db_session.add(other)
    db_session.flush()
    duplicate = d.propose_id(db_session, other.id, None, "isrc", second.value, "manuale")
    with pytest.raises(archive.ArchiveError, match="altro soggetto"):
        d.confirm_id(db_session, duplicate, user.id, False)


@pytest.mark.parametrize(
    "kind,value,is_track",
    [
        ("upc", "123456789012", True),
        ("isrc", "ITABC2600001", False),
        ("upc", "123456789013", False),
        ("spotify_track", "bad", True),
        ("store_url", "javascript:alert(1)", True),
    ],
)
def test_identifier_validation(kind, value, is_track):
    with pytest.raises(archive.ArchiveError):
        d.normalize_identifier(kind, value, is_track)


def test_valid_upc():
    assert d.normalize_identifier("upc", "036000291452", False) == "036000291452"


def test_spotify_identifier_keeps_a_complete_canonical_url():
    spotify_id = "6X7xz6MicsTEjTPXnuAjhe"
    assert (
        d.normalize_identifier(
            "spotify_track",
            f"https://open.spotify.com/intl-it/track/{spotify_id}?si=test",
            True,
        )
        == f"https://open.spotify.com/track/{spotify_id}"
    )


def test_legacy_transfer_explicit_and_track_bound(
    logged_client, db_session, track, archive_env, wav_bytes
):
    path = archive_env / "legacy.wav"
    path.write_bytes(wav_bytes)
    asset = Asset(
        track_id=track.id,
        original_filename="legacy.wav",
        content_type="audio/wav",
        size_bytes=len(wav_bytes),
        sha256=hashlib.sha256(wav_bytes).hexdigest(),
        kind=AssetKind.SOURCE,
        state=AssetState.UPLOADED,
        storage_path=str(path),
        expires_at=g.now() + timedelta(hours=1),
    )
    db_session.add(asset)
    db_session.commit()
    expiry = asset.expires_at
    h = headers(logged_client)
    assert (
        logged_client.post(
            f"/api/catalog/tracks/{track.id + 100}/transfer/{asset.id}",
            headers=h,
            json={"confirm": True},
        ).status_code
        == 409
    )
    result = logged_client.post(
        f"/api/catalog/tracks/{track.id}/transfer/{asset.id}",
        headers=h,
        json={"confirm": True},
    )
    assert result.status_code == 200, result.text
    assert asset.expires_at == expiry and path.exists()
    assert logged_client.get(f"/api/assets/{asset.id}/export").status_code == 403


def test_legacy_artwork_transfer_and_dossier_prompt(
    logged_client, db_session, track, archive_env, cover_bytes
):
    """La copertina del vecchio wizard (Track.artwork_path) non e' nell'

    archivio: il dossier deve segnalarla e offrire il trasferimento, stesso
    schema gia' in uso per il master legacy sopra.
    """
    path = archive_env / "legacy-cover.jpg"
    path.write_bytes(cover_bytes)
    track.artwork_path = str(path)
    db_session.commit()

    page = logged_client.get(f"/brani/{track.id}")
    assert "Trasferisci nell'archivio persistente" in page.text
    assert f"/api/tracks/{track.id}/artwork" in page.text

    result = logged_client.post(
        f"/api/catalog/tracks/{track.id}/transfer-artwork",
        headers=headers(logged_client),
        json={"confirm": True},
    )
    assert result.status_code == 200, result.text
    assert result.json()["role"] == "cover"
    assert path.exists()  # la copia legacy non viene toccata

    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert any(m["role"] == "cover" for m in detail["media"])


def test_cover_delivery_accepts_png_not_only_jpg(db_session, user, track, archive_env):
    """Confermato dall'autore: nessun problema di caricamento PNG su

    DistroKid o SoundCloud; le linee guida ufficiali Spotify accettano
    esplicitamente "TIFF, PNG, or JPG", non solo JPG.
    """
    path = archive_env / "cover.png"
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
    cover = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(path.read_bytes()), "c.png"
    )
    db_session.commit()
    assert cover.content_type == "image/png"
    assert d.cover_delivery_ok(cover) is True
    assert d.COVER_DELIVERY_FORMATS[cover.content_type] == ".png"


def test_track_cover_falls_back_to_older_available_version(
    db_session, user, track, archive_env, cover_bytes
):
    """Eliminare l'ultima versione non deve far sparire la copertina se una

    precedente e' ancora archiviata: il wizard tornava a chiederla da capo.
    """
    first = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(cover_bytes), "c1.jpg"
    )
    second = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(cover_bytes), "c2.jpg"
    )
    db_session.commit()
    assert g.track_cover(track) is not None

    archive.delete(db_session, second, user.id)
    db_session.commit()

    assert g.track_cover(track) == str(archive.media_path(first))


def test_dossier_shows_cover_characteristics_and_delivery_eligibility(
    logged_client, prepared, db_session, user, archive_env
):
    """L'autore ha chiesto le caratteristiche del file: senza, scopriva solo

    al salvataggio della release che la copertina non era idonea.
    """
    _, _, cover = prepared
    page = logged_client.get(f"/brani/{cover.track_id}")
    assert "1000×1000 px" in page.text
    assert "image/jpeg" in page.text
    assert "Pronta per la consegna" in page.text

    small_path = archive_env / "small-cover.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=500x500",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(small_path),
        ],
        check=True,
    )
    archive.store(
        db_session,
        cover.track_id,
        user.id,
        "cover",
        io.BytesIO(small_path.read_bytes()),
        "small.jpg",
    )
    db_session.commit()

    page = logged_client.get(f"/brani/{cover.track_id}")
    assert "500×500 px" in page.text
    assert "Non idonea per la consegna" in page.text
    assert "Conferma copertina" in page.text
    assert "Scegli tu il ritaglio" not in page.text
    assert "Scarica / verifica al 100%" not in page.text
    assert "Usa questa copertina" not in page.text


def test_dossier_shows_and_saves_spotify_link(
    logged_client, db_session, track, archive_env
):
    """Link store visibili e modificabili solo nella fase post-pubblicazione."""
    track.spotify_ref_id = "6X7xz6MicsTEjTPXnuAjhe"
    track.spotify_ref_type = "track"
    db_session.commit()

    page = logged_client.get(f"/brani/{track.id}")
    assert "https://open.spotify.com/track/6X7xz6MicsTEjTPXnuAjhe" in page.text
    assert 'id="brano-form"' in page.text
    # I link stanno nel modulo unico dei codici (SIP-0058).
    assert 'id="codici-form"' in page.text
    assert 'name="spotify_url"' in page.text
    assert 'name="smartlink_url"' in page.text
    assert 'name="spotify_url"' in page.text
    brano_form = page.text.split('id="brano-form"', 1)[1].split("</form>", 1)[0]
    assert 'name="spotify_url"' not in brano_form
    rights = page.text.split('id="crediti-form"', 1)[1].split("</form>", 1)[0]
    release = page.text.split('id="release-form"', 1)[1].split("</form>", 1)[0]
    for field in ("explicit", "previously_released", "original_release_date"):
        assert f'name="{field}"' not in brano_form
        assert f'name="{field}"' in release
    assert 'name="composition_type"' not in brano_form
    assert 'name="composition_type"' in rights
    assert "Data della pubblicazione precedente" in release
    assert "Data effettiva e link della nuova pubblicazione" in release

    result = logged_client.patch(
        f"/api/tracks/{track.id}",
        headers=headers(logged_client),
        json={"smartlink_url": "https://distrokid.com/hyperfollow/example"},
    )
    assert result.status_code == 200
    db_session.refresh(track)
    assert track.smartlink_url == "https://distrokid.com/hyperfollow/example"
    assert track.spotify_ref_id == "6X7xz6MicsTEjTPXnuAjhe"  # non toccato


def test_cover_adapt_queue_reuse_cancel_dependencies(prepared, db_session, user):
    _, _, cover = prepared
    job = cover_adapt.enqueue(db_session, cover, user.id)
    assert cover_adapt.enqueue(db_session, cover, user.id).id == job.id
    assert job.source_id is None and job.source_media_id == cover.id
    assert archive.dependencies(db_session, cover)["jobs"] == [job.id]
    archive.delete(db_session, cover, user.id)
    assert job.state == "cancel_requested"


def test_canvas_profile_accepts_audio_track(archive_env):
    """Un Canvas con traccia audio va accettato: Spotify lo mette in loop

    mutandolo in riproduzione, non lo rifiuta al caricamento (verificato
    dall'autore su un Canvas reale caricato con audio). La doc ufficiale
    sconsiglia contenuto vocale per il mancato sincrono, non vieta la
    traccia audio nel file.
    """
    path = archive_env / "social.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=540x960:r=24",
            "-f",
            "lavfi",
            "-i",
            "anullsrc",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )
    assert archive.inspect(path, "canvas")[0] == "video/mp4"
    assert archive.inspect(path, "video")[0] == "video/mp4"


def test_canvas_profile_rejects_wrong_dimensions(archive_env):
    path = archive_env / "wrong-dims.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=1080x1080:r=24",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    with pytest.raises(archive.ArchiveError, match="Canvas"):
        archive.inspect(path, "canvas")


def test_canvas_accepts_out_of_range_duration_and_height_with_warning(archive_env):
    """Durata/altezza fuori soglia non bloccano l'archiviazione (richiesta

    dell'autore su un Canvas reale accettato da Spotify solo via app
    mobile): archiviare comunque, ma segnalare che serve l'app mobile.
    """
    path = archive_env / "too-long-and-tall.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=720x1280:r=24",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    mime, tech = archive.inspect(path, "canvas")
    assert mime == "video/mp4"
    warning = tech["canvas_warning"]
    assert "durata" in warning and "10.0" in warning
    assert "altezza" in warning and "1280" in warning
    assert "app mobile" in warning


def test_canvas_rejects_wrong_aspect_ratio_even_with_warning_worthy_size(archive_env):
    """Fuori 9:16 resta bloccante: nessuna app lo corregge da sola."""
    path = archive_env / "wrong-ratio.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=1000x1000:r=24",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    with pytest.raises(archive.ArchiveError, match="9:16"):
        archive.inspect(path, "canvas")


def test_upload_http_actual_mime_and_private_bytes(
    logged_client, db_session, track, archive_env, wav_bytes
):
    response = logged_client.post(
        f"/api/catalog/tracks/{track.id}/media",
        headers=headers(logged_client),
        data={"role": "master"},
        files={"file": ("misleading.jpg", wav_bytes, "image/jpeg")},
    )
    assert response.status_code == 200, response.text
    media = response.json()
    assert media["content_type"] == "audio/wav"
    assert (
        logged_client.get(f"/api/catalog/media/{media['id']}/download").content
        == wav_bytes
    )
    assert "storage_path" not in media


def test_approved_unsubmitted_cannot_be_published(
    logged_client, prepared, db_session, user
):
    release, _, _ = prepared
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    db_session.commit()
    response = logged_client.post(
        f"/api/catalog/releases/{release.id}/state",
        headers=headers(logged_client),
        json={
            "state": "published",
            "note": "Nessuna ricevuta",
            "actual_date": "2026-09-08",
        },
    )
    assert response.status_code == 409


def test_discard_package_only_before_receipt(logged_client, prepared, db_session, user):
    """Approvato due volte per errore: il pacchetto non ancora consegnato si

    elimina, uno con ricevuta registrata resta un record immutabile.
    """
    release, _, _ = prepared
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    db_session.commit()
    package_id = package.id

    denied = logged_client.delete(f"/api/catalog/packages/{package_id}")
    assert denied.status_code == 400  # niente CSRF

    result = logged_client.delete(
        f"/api/catalog/packages/{package_id}", headers=headers(logged_client)
    )
    assert result.status_code == 200, result.text
    assert db_session.get(DistributionPackage, package_id) is None

    package2 = d.preview(db_session, release)
    d.approve(db_session, package2, package2.digest, user.id)
    package2.receipt = {
        "reference": "ABC123",
        "submitted_at": "2026-01-01T00:00:00Z",
        "user_id": user.id,
    }
    db_session.commit()
    result2 = logged_client.delete(
        f"/api/catalog/packages/{package2.id}", headers=headers(logged_client)
    )
    assert result2.status_code == 409
    assert db_session.get(DistributionPackage, package2.id) is not None


def test_import_atomic_and_no_title_match(logged_client, track, db_session):
    h = headers(logged_client)
    rows = [
        {
            "track_id": track.id,
            "kind": "isrc",
            "value": "ITABC2600099",
            "source": "catalogo.xlsx",
        }
    ]
    response = logged_client.post(
        "/api/catalog/identifiers/propose", headers=h, json=rows
    )
    assert response.status_code == 200
    assert response.json()[0]["status"] == "proposed"
    assert (
        logged_client.post(
            "/api/catalog/identifiers/propose", headers=h, json=rows
        ).json()[0]["id"]
        == response.json()[0]["id"]
    )
    assert (
        logged_client.post(
            "/api/catalog/identifiers/propose",
            headers=h,
            json=[{"title": track.title, "kind": "isrc", "value": "ITABC2600099"}],
        ).status_code
        == 422
    )


def test_legacy_album_candidates_group_shared_reference(db_session, track):
    from app.api.catalog import legacy_album_candidates

    track.spotify_ref_type, track.spotify_ref_id = "album", "a" * 22
    second = Track(
        title="Seconda traccia", spotify_ref_type="album", spotify_ref_id="a" * 22
    )
    db_session.add(second)
    db_session.flush()
    rows = legacy_album_candidates(db_session)
    assert len(rows) == 1 and len(rows[0]["tracks"]) == 2
    assert db_session.query(Release).count() == 0


def test_legacy_download_and_zip_strip_private_tags(
    logged_client, prepared, db_session, user, tmp_path
):
    release, old_master, _ = prepared
    source = tmp_path / "tagged.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=0.3",
            "-metadata",
            "comment=made with suno; private-id",
            str(source),
        ],
        check=True,
    )
    original = source.read_bytes()
    master = archive.store(
        db_session,
        old_master.track_id,
        user.id,
        "master",
        io.BytesIO(original),
        "suno.wav",
    )
    db_session.commit()
    response = logged_client.get(f"/api/catalog/media/{master.id}/download")
    assert response.status_code == 200
    assert b"suno" not in response.content
    assert b"Lavf" not in response.content
    assert archive.media_path(master).read_bytes() == original
    preview_url = f"/api/catalog/media/{master.id}/preview"
    preview = logged_client.get(preview_url)
    assert preview.status_code == 200 and preview.content == response.content
    partial = logged_client.get(preview_url, headers={"Range": "bytes=8-35"})
    assert partial.status_code == 206 and partial.content == response.content[8:36]
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    with d.export_zip(db_session, package) as stream, zipfile.ZipFile(stream) as zipped:
        manifest = json.loads(zipped.read("manifest.json"))
        entry = next(e for e in manifest["files"] if e["media_id"] == master.id)
        clean = zipped.read(entry["name"])
        assert b"suno" not in clean and b"Lavf" not in clean
        assert entry["sha256"] == hashlib.sha256(clean).hexdigest()
        assert entry["bytes"] == len(clean)
        assert entry["source_sha256"] == master.sha256
    assert package.manifest["files"][1]["sha256"] == master.sha256


def test_package_button_and_release_edit_roundtrip(logged_client, prepared, db_session):
    release, master, _ = prepared
    url = f"/brani/{master.track_id}?release_id={release.id}"
    assert f'data-preview="{release.id}"' in logged_client.get(url).text
    package = d.preview(db_session, release)
    db_session.commit()
    assert f'data-preview="{release.id}"' not in logged_client.get(url).text
    snapshot = logged_client.get(f"/api/catalog/releases/{release.id}").json()
    snapshot["release"]["data"]["genre"] = "Jazz"
    edited = logged_client.put(
        f"/api/catalog/releases/{release.id}",
        json={
            "title": "Titolo modificato",
            "kind": snapshot["release"]["kind"],
            "data": snapshot["release"]["data"],
            "tracks": [
                {"track_id": t["id"], "disc": t["disc"], "position": t["position"]}
                for t in snapshot["tracks"]
            ],
        },
        headers=headers(logged_client),
    )
    assert edited.status_code == 200
    assert f'data-preview="{release.id}"' in logged_client.get(url).text
    db_session.refresh(release)
    newer = d.preview(db_session, release)
    assert newer.version == package.version + 1
    assert newer.manifest["release"]["data"]["genre"] == "Jazz"
    assert package.manifest["release"]["title"] == "Singolo"


def test_download_names_include_title_and_zip_pinned_release(
    logged_client, prepared, db_session, user
):
    release, master, _ = prepared
    media = logged_client.get(f"/api/catalog/media/{master.id}/download")
    assert "Brano in preparazione" in media.headers["content-disposition"]
    package = d.preview(db_session, release)
    d.approve(db_session, package, package.digest, user.id)
    db_session.commit()
    zipped = logged_client.get(f"/api/catalog/packages/{package.id}/download")
    assert zipped.status_code == 200
    assert (
        f"Brano in preparazione-release-{release.id}-v{package.version}.zip"
        in zipped.headers["content-disposition"]
    )


def test_master_waveform_panel_carries_the_peak_marks(
    prepared, db_session, logged_client
):
    """La forma d'onda del master compare solo con una misura (SIP-0079).

    Senza guadagno previsto non c'e' niente da marcare, e una forma d'onda
    senza riferimenti sarebbe solo un disegno. Con la misura, le soglie
    arrivano in pagina gia' calcolate: il JavaScript disegna, non decide.
    """
    from app.models import MasterLoudnessAnalysis

    _, master, _ = prepared
    body = logged_client.get(f"/brani/{master.track_id}").text
    assert "data-peak-panel" not in body
    assert "Durata 00:04" in body

    profile = loudness.profile()
    db_session.add(
        MasterLoudnessAnalysis(
            key=loudness.analysis_key(master),
            media_id=master.id,
            profile=profile["id"],
            target_lufs=profile["target_lufs"],
            true_peak_ceiling_dbtp=profile["true_peak_ceiling_dbtp"],
            integrated_lufs=-15.13,
            true_peak_dbtp=0.28,
            lra_lu=5.6,
            threshold_lufs=-25.0,
            target_offset_db=0.0,
            loudness_status="piu_basso",
            peak_status="entro_soglia",
            measured={},
        )
    )
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    marks = loudness.peak_marks(
        {
            "target_lufs": profile["target_lufs"],
            "true_peak_ceiling_dbtp": profile["true_peak_ceiling_dbtp"],
            "integrated_lufs": -15.13,
            "true_peak_dbtp": 0.28,
        }
    )
    assert f'data-peak-panel="{master.id}"' in body
    assert f'data-ceiling="{marks["ceiling"]}"' in body
    assert f'data-threshold="{marks["threshold"]}"' in body
    # I testi passano dal catalogo, con il segnaposto che il disegno riempie.
    # Sempre aperti, senza mostra/nascondi: un titolo, non un pulsante.
    assert f'<section class="peak-panel" data-peak-panel="{master.id}"' in body
    assert f'<section class="spectrum-panel" data-spectrum="{master.id}">' in body
    assert "<summary>Forma d&#39;onda e picchi</summary>" not in body
    assert "<summary>Profilo di banda" not in body
    assert "Istanti oltre il tetto dopo il guadagno: {times}" in body
    # Molti istanti non sono una lista: sono il livello di tutto il brano, e
    # la pagina lo dice come diagnosi (misurato: 57 istanti su 4:53).
    assert "non un punto da correggere" in body
    assert "{first}" in body and "{last}" in body
    assert "picco di campione" not in body
    assert "Misura il segnale" not in body
    assert "data-spectrum-compare" not in body
    assert "data-spectrum-reference" not in body


def test_audio_workbench_receives_the_track_title(prepared, track, logged_client):
    """Il titolo serve alla schermata di blocco del telefono, durante l'ascolto."""
    _, master, _ = prepared
    body = logged_client.get(f"/brani/{master.track_id}").text
    island = 'data-vue-island="audio-workbench" data-props=\''
    props = body.split(island, 1)[1].split("'", 1)[0]
    decoded = json.loads(html.unescape(props))
    assert decoded["title"] == track.title


def test_audio_workbench_receives_the_cover(
    prepared, track, logged_client, db_session, tmp_path
):
    """La copertina va in auto e sulla schermata di blocco (SIP-0089)."""
    _, master, _ = prepared
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")
    track.artwork_path = str(cover)
    db_session.commit()
    body = logged_client.get(f"/brani/{master.track_id}").text
    island = 'data-vue-island="audio-workbench" data-props=\''
    props = json.loads(html.unescape(body.split(island, 1)[1].split("'", 1)[0]))
    assert props["artwork"].startswith(f"/api/tracks/{track.id}/artwork?thumbnail=1&v=")


def test_band_and_waveform_panels_load_when_visible_not_on_toggle():
    """Aperti sempre, ma decodificano audio: si caricano quando si vedono.

    Il cambio fra originale e master carica i grafici della versione visibile.
    """
    script = Path("app/static/catalog.js").read_text()
    panels = script.split("const whenVisible", 1)[1]
    assert "IntersectionObserver" in panels
    assert "whenVisible(panel," in panels.split("data-peak-panel", 1)[0]
    assert "whenVisible(panel," in panels.split("data-peak-panel", 1)[1]
    assert "addEventListener('toggle'" not in panels


def test_release_declarations_follow_only_the_selected_track(
    logged_client, track, db_session, archive_env
):
    other = Track(title="Altro brano")
    db_session.add(other)
    db_session.commit()
    payload = {
        "title": "Due brani",
        "kind": "album",
        "tracks": [{"track_id": other.id, "position": 1}],
        "declarations": {
            "track_id": track.id,
            "expected_revision": 0,
            "explicit": True,
            "previously_released": True,
            "original_release_date": "2021-10-10",
        },
    }
    url = "/api/catalog/releases"
    auth = headers(logged_client)
    assert logged_client.post(url, json=payload, headers=auth).status_code == 422
    payload["tracks"].append({"track_id": track.id, "position": 2})
    result = logged_client.post(url, json=payload, headers=auth)
    assert result.status_code == 200
    db_session.refresh(track)
    db_session.refresh(other)
    assert track.catalog["explicit"] is True
    assert track.catalog["original_release_date"] == "2021-10-10"
    assert track.catalog["artist"] == "Interprete"
    assert track.catalog_revision == 1
    assert other.catalog_revision == 0
    payload["title"] = "Titolo obsoleto"
    edit = f"{url}/{result.json()['id']}"
    assert logged_client.put(edit, json=payload, headers=auth).status_code == 409
    assert logged_client.get(edit).json()["release"]["title"] == "Due brani"


def test_publication_lookup_only_suggests_safe_links(logged_client, track, monkeypatch):
    token = "test-token"
    monkeypatch.setattr(get_settings(), "sp_musicfetch_token", token)
    code = "ITB252400001"
    spotify = "https://open.spotify.com/track/" + "a" * 22

    def fake_get(client, url, **kwargs):
        assert url == "https://api.musicfetch.io/isrc"
        assert kwargs["params"]["isrc"] == code
        assert kwargs["headers"]["x-token"] == token
        return {
            "result": {
                "isrc": code,
                "services": {
                    "spotify": {"link": spotify},
                    "youtube": {"link": "https://youtube.com.bad.test/watch?v=test"},
                    "appleMusic": {"link": "https://music.apple.com/it/song/123"},
                    "deezer": {"link": "https://www.deezer.com/track/1"},
                },
            }
        }

    monkeypatch.setattr(store_links, "_get", fake_get)
    url = f"/api/catalog/tracks/{track.id}/store-links"
    h = headers(logged_client)
    missing = logged_client.post(url, json={"isrc": code})
    assert missing.status_code == 400
    assert "CSRF" in missing.json()["detail"]
    assert logged_client.post(url, json={"isrc": "!" * 12}, headers=h).status_code == 400
    reply = logged_client.post(url, json={"isrc": "it-b25-24-00001"}, headers=h)
    assert reply.status_code == 200
    assert token not in reply.text
    assert reply.json()["links"]["spotify_track"] == spotify
    assert "youtube_video" not in reply.json()["links"]
    page = logged_client.get(f"/brani/{track.id}").text
    assert page.count('name="spotify_url"') == 1
    assert "Per risultare pronto servono" not in page
    assert "Cerca link" in page
    assert spotify not in page


def test_deezer_apple_lookup_checks_release_and_flags_artist(monkeypatch):
    def fake_get(client, url, **kwargs):
        if "/track/isrc:" in url:
            return {
                "id": 8, "isrc": "ITB252400001", "title": "Title",
                "track_position": 1, "disk_number": 1,
                "artist": {"name": "Artist"}, "album": {"id": 7},
            }
        if "/album/" in url:
            return {"upc": "123456789012"}
        assert kwargs["params"]["upc"] == "123456789012"
        return {"results": [{
            "kind": "song", "artistName": "Another spelling", "trackName": "Title",
            "trackNumber": 1, "discNumber": 1,
            "trackViewUrl": "https://music.apple.com/it/album/title/1?i=2",
        }]}

    monkeypatch.setattr(store_links, "_get", fake_get)
    result = store_links.lookup("ITB252400001", "")
    assert result["apple_artist"] == "Another spelling"
    assert set(result["links"]) == {"deezer", "apple_music", "itunes"}
    assert store_links.lookup("ITB252400002", "")["links"] == {}
