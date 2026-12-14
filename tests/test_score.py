"""SIP-0061: lo spartito e il MIDI."""

from __future__ import annotations

import io
import zipfile

import pytest

from app.config import get_settings
from app.models import RightsDocument, Track
from app.services import track_archive as archive
from tests.conftest import _csrf_from

PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
MIDI = b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00\x60MTrk\x00\x00\x00\x04\x00\xff\x2f\x00"
MUSICXML = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<score-partwise version="4.0"><part-list/></score-partwise>'
)


def _mxl() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archivio:
        archivio.writestr("mimetype", "application/vnd.recordare.musicxml")
        archivio.writestr("META-INF/container.xml", "<container/>")
    return out.getvalue()


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


@pytest.fixture
def track(db_session):
    row = Track(title="Con partitura", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def headers(logged_client):
    return {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}


# ── cosa si accetta ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name,data,kind",
    [
        ("spartito.pdf", PDF, "pdf"),
        ("traccia.mid", MIDI, "midi"),
        ("opera.musicxml", MUSICXML, "musicxml"),
    ],
)
def test_open_formats_are_stored(
    db_session, user, track, archive_env, name, data, kind
):
    media = archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(data), name
    )
    db_session.commit()
    assert media.technical["format"] == kind


def test_a_compressed_musicxml_is_stored(db_session, user, track, archive_env):
    media = archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(_mxl()), "opera.mxl"
    )
    assert media.technical["format"] == "mxl"


def test_a_file_that_lies_about_its_name_is_refused(
    db_session, user, track, archive_env
):
    """Il tipo lo dicono i byte iniziali, mai il nome."""
    with pytest.raises(archive.ArchiveError):
        archive.store(
            db_session,
            track.id,
            user.id,
            "score",
            io.BytesIO(b"non sono un midi"),
            "bugiardo.mid",
        )


def test_a_proprietary_editor_format_is_refused(db_session, user, track, archive_env):
    """Un archivio che li accetta promette una conservazione che non mantiene."""
    with pytest.raises(archive.ArchiveError) as exc:
        archive.store(
            db_session,
            track.id,
            user.id,
            "score",
            io.BytesIO(b"\x00\x01SIBELIUS\x00"),
            "opera.sib",
        )
    assert "MusicXML" in str(exc.value)


def test_a_zip_that_is_not_a_score_is_refused(db_session, user, track, archive_env):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archivio:
        archivio.writestr("qualsiasi.txt", "niente")
    with pytest.raises(archive.ArchiveError):
        archive.store(
            db_session, track.id, user.id, "score", io.BytesIO(out.getvalue()), "x.mxl"
        )


# ── la sezione ──────────────────────────────────────────────────────────────


def _panel(page: str) -> str:
    import re

    start = page.index('<section id="documentazione" class="panel dossier-panel"')
    nxt = re.search(r'<section id="\w+" class="panel dossier-panel"', page[start + 10 :])
    return page[start : start + 10 + nxt.start()] if nxt else page[start:]


def test_the_section_is_in_the_documents_tab(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text)
    assert 'data-section="partitura"' in panel
    assert 'id="partitura" role="tabpanel" hidden' in panel
    assert "partitura-form" in panel


def test_an_empty_section_says_so(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text)
    assert "Nessuno spartito caricato" in panel


def test_what_is_there_is_listed_with_its_format(
    logged_client, db_session, user, track, archive_env
):
    archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(MIDI), "traccia.mid"
    )
    db_session.commit()
    panel = _panel(logged_client.get(f"/brani/{track.id}").text)
    assert "traccia.mid" in panel
    assert "MIDI" in panel


# ── la rotta ────────────────────────────────────────────────────────────────


def test_the_route_stores_a_score(logged_client, track, archive_env, headers):
    got = logged_client.post(
        f"/api/catalog/tracks/{track.id}/partitura",
        files={"file": ("spartito.pdf", PDF, "application/pdf")},
        headers=headers,
    )
    assert got.status_code == 200, got.text
    scores = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["scores"]
    assert [s["filename"] for s in scores] == ["spartito.pdf"]
    assert scores[0]["label"] == "Spartito PDF"


def test_the_route_needs_a_session(logged_client, track, archive_env, headers):
    logged_client.cookies.clear()
    got = logged_client.post(
        f"/api/catalog/tracks/{track.id}/partitura",
        files={"file": ("spartito.pdf", PDF, "application/pdf")},
        headers=headers,
    )
    assert got.status_code in (401, 403)


def test_a_score_downloads_identical(
    logged_client, db_session, user, track, archive_env
):
    media = archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(MIDI), "traccia.mid"
    )
    db_session.commit()
    got = logged_client.get(f"/api/catalog/media/{media.id}/download")
    assert got.status_code == 200
    assert got.content == MIDI
    assert got.headers["content-disposition"].endswith('.mid"')


# ── confini ─────────────────────────────────────────────────────────────────


def test_a_score_does_not_make_the_track_incomplete(logged_client, track):
    """Un brano senza spartito non e' incompleto."""
    status = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]
    assert "partitura" not in status


def test_a_deleted_score_disappears(db_session, user, track, archive_env):
    from app.api.catalog import scores_for

    media = archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(MIDI), "traccia.mid"
    )
    db_session.commit()
    assert len(scores_for(db_session, track.id)) == 1
    archive.delete(db_session, media, user.id)
    db_session.commit()
    assert scores_for(db_session, track.id) == []


def test_documents_tab_ready_only_with_document_and_available_score(
    logged_client, db_session, user, track, archive_env
):
    def status():
        return logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"][
            "documentazione"
        ]["code"]

    assert status() == "todo"
    score = archive.store(
        db_session, track.id, user.id, "score", io.BytesIO(MIDI), "score.mid"
    )
    db_session.commit()
    assert status() == "todo"
    db_session.add(
        RightsDocument(
            track_id=track.id,
            title="Documento",
            category="other",
            state="draft",
            created_by=user.id,
        )
    )
    db_session.commit()
    assert status() == "ready"
    archive.delete(db_session, score, user.id)
    db_session.commit()
    assert status() == "todo"
