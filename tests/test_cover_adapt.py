"""Adattamento automatico copertina 3000x3000 con revisione (SIP-0027)."""

import io
import subprocess

import pytest
from PIL import Image, ImageCms
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import cover_adapt
from app.services import distribution as d
from app.services import generation as g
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
    track = Track(title="Brano con copertina da adattare", catalog={})
    db_session.add(track)
    db_session.commit()
    return track


def _image_bytes(path, size, color="blue"):
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
            "-i", f"color=c={color}:s={size}",
            "-frames:v", "1", "-threads", "1", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def _embed_profile(path, profile):
    with Image.open(path) as opened:
        image = opened.copy()
    image.save(path, icc_profile=profile)
    return path.read_bytes()


def _test_rgb_profile():
    """Profilo RGB valido generato localmente, marcato non-sRGB per i test."""
    profile = bytearray(
        ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    )
    source_name = "sRGB built-in".encode("utf-16-be")
    test_name = "Test RGB v001".encode("utf-16-be")
    offset = profile.find(source_name)
    assert offset >= 0
    profile[offset:offset + len(source_name)] = test_name
    return bytes(profile)


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_non_srgb_square_cover_requires_adaptation(
    db_session, user, track, archive_env
):
    path = archive_env / "a98-square.jpg"
    _image_bytes(path, "1000x1000", "red")
    source = _embed_profile(path, _test_rgb_profile())

    media = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(source), "a98.jpg"
    )

    assert media.technical["color_mode"] == "RGB"
    assert media.technical["color_space"] == "other"
    assert "Test RGB v001" in media.technical["color_profile"]
    assert d.cover_delivery_ok(media) is False


def test_enqueue_requires_cover_role_and_available(
    db_session, user, track, archive_env
):
    other_role = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(_image_bytes(
            archive_env / "photo.jpg", "800x800"
        )), "p.jpg"
    )
    db_session.commit()
    with pytest.raises(cover_adapt.CoverAdaptError, match="copertina disponibile"):
        cover_adapt.enqueue(db_session, other_role, user.id)


def test_execute_skips_already_conforming_source(db_engine, archive_env):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="cover-adapt-worker@example.test", password_hash="unused")
        track = Track(title="Cover adapt worker conforme", catalog={})
        session.add_all([account, track])
        session.flush()
        conforming_path = archive_env / "conforming.jpg"
        _image_bytes(conforming_path, "3000x3000")
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        conforming = _embed_profile(conforming_path, srgb)
        source = archive.store(
            session, track.id, account.id, "cover", io.BytesIO(conforming), "c.jpg"
        )
        job = cover_adapt.enqueue(session, source, account.id)
        session.commit()
        job_id, source_id, track_id = job.id, source.id, track.id
    try:
        from app.services.generation_runner import execute

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            assert job.output_media_id == source_id
            versions = list(
                session.query(TrackMedia).filter_by(track_id=track_id, role="cover")
            )
            assert len(versions) == 1  # nessuna nuova versione creata
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_execute_produces_square_3000_from_non_square_source(db_engine, archive_env):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="cover-adapt-worker2@example.test", password_hash="unused")
        track = Track(title="Cover adapt worker landscape", catalog={})
        session.add_all([account, track])
        session.flush()
        # Lato corto 3200 >= target 3000: nessun ingrandimento necessario.
        landscape_path = archive_env / "landscape.png"
        _image_bytes(landscape_path, "4000x3200", "red")
        landscape = _embed_profile(landscape_path, _test_rgb_profile())
        source = archive.store(
            session, track.id, account.id, "cover", io.BytesIO(landscape), "c.png"
        )
        job = cover_adapt.enqueue(
            session, source, account.id, {"focal_x": 0.8, "focal_y": 0.25}
        )
        session.commit()
        job_id, source_id = job.id, source.id
    try:
        from app.services.generation_runner import execute

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            output = session.get(TrackMedia, job.output_media_id)
            source = session.get(TrackMedia, source_id)
            assert output.id != source.id
            assert output.content_type == "image/jpeg"
            assert output.technical["width"] == 3000
            assert output.technical["height"] == 3000
            assert output.source_media_id == source.id
            assert output.technical["cover_recipe"]["focal_x"] == 0.8
            assert output.technical["cover_recipe"]["renderer"] == "cover-adapt-v2"
            assert "convertito da Test RGB v001" in output.technical[
                "color_profile"
            ]
            with Image.open(archive.media_path(output)) as rendered:
                profile = ImageCms.ImageCmsProfile(
                    io.BytesIO(rendered.info["icc_profile"])
                )
                assert "srgb" in ImageCms.getProfileDescription(profile).casefold()
            assert rendered.mode == "RGB"
            assert not rendered.getexif()
            assert output.technical["color_space"] == "sRGB"
            assert d.cover_delivery_ok(output) is True
            # L'originale non e' toccato dall'elaborazione.
            assert archive.media_path(source).read_bytes() == landscape
            assert "cover_upscale_warning" not in output.technical
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_srgb_jpeg_flattens_alpha_on_recipe_background(tmp_path):
    source = tmp_path / "transparent.png"
    output = tmp_path / "cover.jpg"
    Image.new("RGBA", (20, 20), (255, 0, 0, 0)).save(source)

    cover_adapt._write_srgb_jpeg(source, output, "#223344")

    with Image.open(output) as rendered:
        assert rendered.mode == "RGB"
        assert all(
            abs(actual - expected) <= 2
            for actual, expected in zip(
                rendered.getpixel((10, 10)), (34, 51, 68), strict=True
            )
        )
        profile = ImageCms.ImageCmsProfile(io.BytesIO(rendered.info["icc_profile"]))
        assert "srgb" in ImageCms.getProfileDescription(profile).casefold()
        assert not rendered.getexif()


def test_execute_flags_upscale_warning_for_small_source(db_engine, archive_env):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        account = User(email="cover-adapt-worker3@example.test", password_hash="unused")
        track = Track(title="Cover adapt worker piccola", catalog={})
        session.add_all([account, track])
        session.flush()
        small = _image_bytes(archive_env / "small.jpg", "500x500", "green")
        source = archive.store(
            session, track.id, account.id, "cover", io.BytesIO(small), "c.jpg"
        )
        job = cover_adapt.enqueue(
            session,
            source,
            account.id,
            {"mode": "contain", "background": "#223344"},
        )
        session.commit()
        job_id = job.id
    try:
        from app.services.generation_runner import execute

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            assert job.state == "succeeded", job.error
            output = session.get(TrackMedia, job.output_media_id)
            assert "cover_upscale_warning" in output.technical
            assert output.technical["cover_recipe"]["mode"] == "contain"
            assert output.technical["cover_recipe"]["background"] == "#223344"
            assert "profilo origine assente; assunto sRGB" in output.technical[
                "color_profile"
            ]
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def test_select_cover_requires_cover_role_and_updates_track_cover(
    db_session, user, track, archive_env
):
    first = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(
            _image_bytes(archive_env / "c1.jpg", "1000x1000")
        ), "c1.jpg"
    )
    second = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(
            _image_bytes(archive_env / "c2.jpg", "1000x1000", "red")
        ), "c2.jpg"
    )
    db_session.commit()
    # Senza scelta esplicita, vince l'ultima versione (comportamento pre-SIP-0027).
    assert g.track_cover(track) == str(archive.media_path(second))

    archive.select_cover(db_session, first, user.id)
    db_session.commit()
    db_session.refresh(track)
    # La scelta esplicita vince anche se non e' l'ultima versione caricata.
    assert g.track_cover(track) == str(archive.media_path(first))

    other_role = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(
            _image_bytes(archive_env / "p.jpg", "800x800")
        ), "p.jpg"
    )
    db_session.commit()
    with pytest.raises(archive.ArchiveError, match="copertina disponibile"):
        archive.select_cover(db_session, other_role, user.id)


def test_http_endpoints_require_csrf(
    logged_client, db_session, user, track, archive_env
):
    media = archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(
            _image_bytes(archive_env / "c.jpg", "1000x1000")
        ), "c.jpg"
    )
    db_session.commit()

    no_csrf_adapt = logged_client.post(f"/api/catalog/media/{media.id}/adapt-cover")
    assert no_csrf_adapt.status_code == 400

    no_csrf_select = logged_client.post(
        f"/api/catalog/media/{media.id}/select-cover", json={"confirm": True}
    )
    assert no_csrf_select.status_code == 400

    ok_select = logged_client.post(
        f"/api/catalog/media/{media.id}/select-cover",
        headers=headers(logged_client),
        json={"confirm": True},
    )
    assert ok_select.status_code == 200


def test_use_conforming_photo_as_cover_selects_single_image(
    logged_client, db_session, user, track, archive_env
):
    path = archive_env / "photo-ready.jpg"
    _image_bytes(path, "3000x3000")
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    photo = archive.store(
        db_session,
        track.id,
        user.id,
        "photo",
        io.BytesIO(_embed_profile(path, srgb)),
        "photo-ready.jpg",
    )
    db_session.commit()

    response = logged_client.post(
        f"/api/catalog/media/{photo.id}/use-as-cover",
        headers=headers(logged_client),
        json={},
    )
    assert response.status_code == 200
    assert response.json()["action"] == "selected"
    db_session.refresh(track)
    cover = db_session.get(TrackMedia, track.selected_cover_media_id)
    assert cover.role == "cover"
    assert cover.source_media_id == photo.id
    html = logged_client.get(f"/brani/{track.id}").text
    assert 'data-cover-done' in html
    assert "Modifica copertina" in html
    assert f'/media/{cover.id}/download' in html
    assert 'data-goto-tab="video"' in html


def test_confirm_from_photo_selects_only_after_success(db_session, archive_env):
    from app.services.generation_runner import execute

    factory = sessionmaker(bind=db_session.connection(), expire_on_commit=False)
    with factory() as session:
        account = User(email="confirm-cover@example.test", password_hash="unused")
        track = Track(title="Conferma da foto", catalog={})
        session.add_all([account, track])
        session.flush()
        photo = archive.store(
            session, track.id, account.id, "photo",
            io.BytesIO(_image_bytes(archive_env / "portrait.jpg", "800x1200")),
            "portrait.jpg",
        )
        recipe = {"focal_x": 0.75, "zoom": 2.0}
        job = cover_adapt.enqueue(session, photo, account.id, recipe, confirm=True)
        other = cover_adapt.enqueue(session, photo, account.id, recipe, confirm=True)
        assert other.id == job.id
        assert track.selected_cover_media_id is None
        with pytest.raises(cover_adapt.CoverAdaptError, match="Attendi"):
            cover_adapt.enqueue(session, photo, account.id, confirm=True)
        session.commit()
    execute(factory, job.id)
    with factory() as session:
        result = session.get(GenerationJob, job.id)
        assert result.state == "succeeded", result.error
        output = session.get(TrackMedia, result.output_media_id)
        assert output.role == "cover" and output.source_media_id == photo.id
        assert output.technical["width"] == output.technical["height"] == 3000
        assert output.technical["cover_recipe"]["focal_x"] == 0.75
        saved = session.get(Track, track.id)
        assert saved.selected_cover_media_id == output.id
        assert archive.available(session.get(TrackMedia, photo.id))
        saved.selected_cover_media_id = None
        session.flush()
        cached = cover_adapt.enqueue(
            session, session.get(TrackMedia, photo.id), account.id, recipe, confirm=True
        )
        assert cached.id == job.id
        assert saved.selected_cover_media_id == output.id
