"""Bulk archive deletion requires typed consent; isolated temporary files only."""

import io
import re
import wave

import pytest

from app.api import catalog
from app.config import get_settings
from app.models import Asset, AssetKind, AssetState, Track, TrackMedia
from app.services import generation as g
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archived_file(tmp_path, monkeypatch, db_session, user):
    track = Track(title="Conferma eliminazione", catalog={})
    db_session.add(track)
    db_session.flush()
    monkeypatch.setattr(
        get_settings(), "sp_track_archive_path", str(tmp_path / "archive")
    )
    monkeypatch.setattr(get_settings(), "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(get_settings(), "sp_artwork_path", str(tmp_path / "artwork"))
    monkeypatch.setattr(catalog, "kick_dispatcher", lambda: None)
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(22050)
        audio.writeframes(b"\0\0" * 22050)
    media = archive.store(
        db_session,
        track.id,
        user.id,
        "master",
        io.BytesIO(stream.getvalue()),
        "original.wav",
    )
    db_session.commit()
    return media, archive.media_path(media)


@pytest.mark.parametrize("confirmation", [None, "", "elimina", "ELIMINA "])
def test_bulk_delete_rejects_missing_or_inexact_consent(
    logged_client, archived_file, confirmation
):
    media, path = archived_file
    body = {"confirm": True}
    if confirmation is not None:
        body["confirmation"] = confirmation
    csrf = _csrf_from(logged_client.get("/").text)
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{media.track_id}/archive",
        json=body,
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 422
    assert path.is_file()


def test_bulk_delete_removes_files_only_after_exact_consent(
    logged_client, db_session, archived_file
):
    media, path = archived_file
    csrf = _csrf_from(logged_client.get("/").text)
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{media.track_id}/archive",
        json={"confirm": True, "confirmation": "ELIMINA"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    assert not path.exists()
    db_session.refresh(media)
    assert media.deleted_at is not None and media.storage_path is None
    assert db_session.get(Track, media.track_id) is not None


def test_bulk_delete_still_requires_csrf(logged_client, archived_file):
    media, path = archived_file
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{media.track_id}/archive",
        json={"confirm": True, "confirmation": "ELIMINA"},
    )
    assert response.status_code == 400
    assert path.is_file()


def test_delete_command_only_in_last_audio_subsection(logged_client, archived_file):
    media, _ = archived_file
    html = logged_client.get(f"/brani/{media.track_id}").text
    assert html.count('id="delete-archive"') == 1
    # Ultima voce dell'indice dell'audio. Style e gli altri materiali hanno un
    # tab proprio (SIP-0081): l'eliminazione resta qui perche' cancella anche
    # originali e master.
    audio_index = html.split('data-section-index="audio"', 1)[1].split("</div>", 1)[0]
    sections = re.findall(r'data-section="([\w-]+)"', audio_index)
    assert sections[-1] == "audio-delete", sections
    panel = html.split('id="audio-delete"')[1].split("</section>")[0]
    assert 'id="delete-archive"' in panel and "ELIMINA" in panel


def test_bulk_delete_requires_login(client, logged_client, archived_file):
    media, path = archived_file
    csrf = _csrf_from(logged_client.get("/").text)
    logged_client.post("/logout", headers={"X-CSRF-Token": csrf})
    response = client.request(
        "DELETE",
        f"/api/catalog/tracks/{media.track_id}/archive",
        json={"confirm": True, "confirmation": "ELIMINA"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 401
    assert path.is_file()


def test_audio_bulk_delete_preserves_other_media_and_visual_derivatives(
    logged_client, db_session, archived_file, user, tmp_path
):
    media, path = archived_file
    preserved = []
    for role, mime in (
        ("photo", "image/jpeg"),
        ("cover", "image/jpeg"),
        ("video", "video/mp4"),
        ("canvas", "video/mp4"),
        ("document", "application/pdf"),
        ("score", "audio/midi"),
    ):
        target = path.parent / role
        target.write_bytes(b"retained")
        row = TrackMedia(
            track_id=media.track_id,
            uploader_id=user.id,
            role=role,
            version=1,
            original_filename=role,
            content_type=mime,
            size_bytes=8,
            sha256="a" * 64,
            technical={"duration": 6, "width": 720, "height": 1280},
            storage_path=str(target),
        )
        db_session.add(row)
        preserved.append((row, target))
    stem_path = path.parent / "stem"
    stem_path.write_bytes(b"stem")
    stem = TrackMedia(
        track_id=media.track_id,
        uploader_id=user.id,
        role="stem",
        version=1,
        original_filename="stem.wav",
        content_type="audio/wav",
        size_bytes=4,
        sha256="b" * 64,
        technical={},
        storage_path=str(stem_path),
    )
    db_session.add(stem)
    assets = []
    for i, mime in enumerate(("audio/mpeg", "audio/wav", "audio/midi", "video/mp4")):
        target = tmp_path / "vault" / f"copy-{i}"
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"copy")
        asset = Asset(
            track_id=media.track_id,
            derived_from_media_id=media.id,
            original_filename=f"copy-{i}",
            content_type=mime,
            size_bytes=4,
            sha256="c" * 64,
            kind=AssetKind.DERIVED,
            storage_path=str(target),
            expires_at=g.now(),
        )
        db_session.add(asset)
        assets.append((asset, target))
    other = Track(title="Other track", catalog={})
    db_session.add(other)
    db_session.flush()
    other_path = path.parent / "other-master"
    other_path.write_bytes(b"other")
    other_master = TrackMedia(
        track_id=other.id,
        uploader_id=user.id,
        role="master",
        version=1,
        original_filename="other.wav",
        content_type="audio/wav",
        size_bytes=5,
        sha256="d" * 64,
        technical={},
        storage_path=str(other_path),
    )
    db_session.add(other_master)
    track = db_session.get(Track, media.track_id)
    track.selected_cover_media_id = preserved[1][0].id
    db_session.commit()
    csrf = _csrf_from(logged_client.get("/").text)
    deps = logged_client.get(
        f"/api/catalog/tracks/{media.track_id}/archive-dependencies"
    ).json()
    assert {item["media_id"] for item in deps} == {media.id, stem.id}
    response = logged_client.request(
        "DELETE",
        f"/api/catalog/tracks/{media.track_id}/archive",
        json={"confirm": True, "confirmation": "ELIMINA"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.text
    assert not path.exists() and not stem_path.exists()
    for row, target in preserved:
        db_session.refresh(row)
        assert row.deleted_at is None and target.read_bytes() == b"retained"
    for asset, target in assets:
        db_session.refresh(asset)
        if asset.content_type.startswith("audio/"):
            assert not target.exists() and asset.state == AssetState.PURGED
        else:
            assert target.read_bytes() == b"copy" and asset.storage_path
    db_session.refresh(track)
    assert track.selected_master_media_id is None
    assert track.selected_cover_media_id == preserved[1][0].id
    assert other_path.read_bytes() == b"other"
    html = logged_client.get(f"/brani/{media.track_id}").text
    assert 'id="delete-archive"' not in html
