"""SIP-0016/0018 first slice: photos are a collection, not a versioned singleton."""

import io
import subprocess

import pytest

from app.config import get_settings
from app.models import Track
from app.services import distribution as d
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


@pytest.fixture
def track(db_session):
    track = Track(
        title="Brano con foto", catalog=d.Catalog(artist="Interprete").model_dump()
    )
    db_session.add(track)
    db_session.commit()
    return track


@pytest.fixture
def photo_bytes(archive_env):
    def make(color: str) -> bytes:
        path = archive_env / f"{color}.jpg"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=800x800",
                "-frames:v",
                "1",
                "-threads",
                "1",
                str(path),
            ],
            check=True,
        )
        return path.read_bytes()

    return make


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_multiple_photos_all_stay_available_as_a_collection(
    db_session, user, track, archive_env, photo_bytes
):
    first = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("red")), "a.jpg"
    )
    second = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("green")), "b.jpg"
    )
    third = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("blue")), "c.jpg"
    )
    photos = archive.photos_for(db_session, track.id)
    assert [p.id for p in photos] == [first.id, second.id, third.id]
    assert all(archive.available(p) for p in photos)
    # Each upload must append, not tie at the column default: otherwise a
    # newer photo can sort ahead of one uploaded days earlier.
    assert [p.sort_order for p in photos] == [0, 1, 2]


def test_update_photo_validates_role_and_focal_point(
    db_session, user, track, archive_env, photo_bytes
):
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("red")), "a.jpg"
    )
    with pytest.raises(archive.ArchiveError, match="Ruolo"):
        archive.update_photo(
            db_session,
            photo,
            photo_role="invalid",
            caption=None,
            focal_x=None,
            focal_y=None,
        )
    with pytest.raises(archive.ArchiveError, match="focale"):
        archive.update_photo(
            db_session, photo, photo_role=None, caption=None, focal_x=1.5, focal_y=None
        )
    archive.update_photo(
        db_session,
        photo,
        photo_role="ritratto",
        caption="Copertina alternativa",
        focal_x=0.3,
        focal_y=0.7,
    )
    db_session.refresh(photo)
    assert photo.photo_role == "ritratto"
    assert photo.caption == "Copertina alternativa"
    assert (photo.focal_x, photo.focal_y) == (0.3, 0.7)


def test_reorder_requires_exact_same_set_and_persists_order(
    db_session, user, track, archive_env, photo_bytes
):
    a = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("red")), "a.jpg"
    )
    b = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("green")), "b.jpg"
    )
    with pytest.raises(archive.ArchiveError, match="esattamente"):
        archive.reorder_photos(db_session, track.id, [a.id])
    archive.reorder_photos(db_session, track.id, [b.id, a.id])
    photos = archive.photos_for(db_session, track.id)
    assert [p.id for p in photos] == [b.id, a.id]


def test_dossier_shows_photo_collection_and_reorder_endpoint(
    logged_client, db_session, user, track, archive_env, photo_bytes
):
    a = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("red")), "a.jpg"
    )
    b = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo_bytes("green")), "b.jpg"
    )
    db_session.commit()

    page = logged_client.get(f"/brani/{track.id}")
    assert page.status_code == 200
    assert 'data-tab="foto"' in page.text
    assert page.text.count("data-photo-card=") == 2

    resp = logged_client.put(
        f"/api/catalog/media/{a.id}/photo",
        json={
            "photo_role": "backstage",
            "caption": "Prova",
            "focal_x": 0.2,
            "focal_y": 0.8,
        },
        headers=headers(logged_client),
    )
    assert resp.status_code == 200
    db_session.refresh(a)
    assert a.photo_role == "backstage"

    no_csrf = logged_client.put(
        f"/api/catalog/media/{b.id}/photo", json={"caption": "senza csrf"}
    )
    assert no_csrf.status_code == 400

    reordered = logged_client.post(
        f"/api/catalog/tracks/{track.id}/photos/reorder",
        json={"media_ids": [b.id, a.id]},
        headers=headers(logged_client),
    )
    assert reordered.status_code == 200
    photos = archive.photos_for(db_session, track.id)
    assert [p.id for p in photos] == [b.id, a.id]
