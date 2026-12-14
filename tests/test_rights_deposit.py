"""SIP-0038: deposito presso l'ente, quote per tipo di diritto, documenti."""

from __future__ import annotations

import subprocess

import pytest

from app.config import get_settings
from app.models import RightsDocument, Track, TrackMedia
from app.services import track_archive as archive
from app.services.distribution import Catalog, Deposit
from tests.conftest import _csrf_from

PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


@pytest.fixture
def track(db_session):
    from app.services import distribution as d

    row = Track(
        title="Brano da depositare",
        catalog=d.Catalog(
            artist="Interprete",
            rights_confirmed=True,
            credits=[d.Credit(name="Autore diverso", role="composer")],
        ).model_dump(mode="json"),
    )
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def png_bytes(archive_env):
    path = archive_env / "doc.png"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=64x64",
            "-frames:v", "1", "-threads", "1", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


# ── deposito ────────────────────────────────────────────────────────────────


def test_partial_deposit_is_accepted(logged_client, db_session, track):
    """Solo l'ID pratica: durante la compilazione e' la norma."""
    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={"expected_revision": 0, "deposit": {"deposit_id": "DEP-1"}},
    )
    assert response.status_code == 200
    db_session.refresh(track)
    assert track.catalog["deposit"]["deposit_id"] == "DEP-1"
    assert track.catalog["deposit"]["work_id"] == ""


def test_deposit_is_complete_only_with_work_id_and_activation():
    assert not Deposit(deposit_id="D").complete
    assert not Deposit(work_id="W").complete
    assert Deposit(work_id="W", work_activated_on="2026-09-01").complete


def test_activation_before_deposit_is_flagged_not_refused(
    logged_client, db_session, track
):
    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={
            "expected_revision": 0,
            "deposit": {
                "started_on": "2026-09-01",
                "work_id": "W",
                "work_activated_on": "2026-08-01",
            },
        },
    )
    assert response.status_code == 200
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["deposit_check"]["dates_out_of_order"] is True


def test_full_deposit_round_trips_including_dates(logged_client, track):
    payload = {
        "entity": "soundreef",
        "entity_name": "",
        "deposit_id": "DEP-9",
        "mandate": "Totale",
        "started_on": "2026-09-01",
        "state": "completato",
        "work_id": "OP-7",
        "work_genre": "Jazz",
        "work_activated_on": "2026-09-15",
    }
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={"expected_revision": 0, "deposit": payload},
    )
    stored = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert stored["track"]["catalog"]["deposit"] == payload
    assert stored["deposit_check"]["complete"] is True


# ── quote ───────────────────────────────────────────────────────────────────


def test_dem_and_drm_are_independent(logged_client, track):
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={
            "expected_revision": 0,
            "credits": [
                {
                    "name": "Chi Scrive",
                    "role": "songwriter",
                    "dem_share": 100,
                    "drm_share": 70,
                }
            ],
        },
    )
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    credit = detail["track"]["catalog"]["credits"][0]
    assert credit["dem_share"] == 100 and credit["drm_share"] == 70
    # Solo il totale che non fa 100 va segnalato, e la segnalazione e' un dato
    # da mostrare, non un rifiuto.
    assert detail["deposit_check"]["dem_total"] == 100
    assert detail["deposit_check"]["drm_total"] == 70


@pytest.mark.parametrize("value", [-1, 101])
def test_share_outside_the_range_is_refused(logged_client, track, value):
    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={
            "expected_revision": 0,
            "credits": [{"name": "X", "role": "songwriter", "dem_share": value}],
        },
    )
    assert response.status_code == 422


def test_share_is_not_the_deposited_quota():
    """`share` resta la ripartizione dichiarata: non e' quella dell'ente."""
    catalog = Catalog(
        credits=[
            {"name": "X", "role": "songwriter", "share": 50, "dem_share": 100},
        ]
    )
    assert catalog.credits[0].share == 50
    assert catalog.credits[0].dem_share == 100
    assert catalog.credits[0].drm_share is None


# ── documenti ───────────────────────────────────────────────────────────────


def test_pdf_document_is_archived_and_downloadable(
    logged_client, client, db_session, track, archive_env
):
    created = logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={
            "title": "Works Registration",
            "category": "registrazione_opera",
            "state": "confermato",
            "document_date": "2026-09-15",
        },
        files={"file": ("attestato.pdf", PDF, "application/pdf")},
    ).json()
    assert created["content_type"] == "application/pdf"

    download = logged_client.get(f"/api/catalog/media/{created['media_id']}/download")
    assert download.status_code == 200 and download.content == PDF
    client.cookies.clear()
    assert client.get(
        f"/api/catalog/media/{created['media_id']}/download"
    ).status_code == 401


def test_a_file_renamed_pdf_is_refused(logged_client, track, archive_env):
    response = logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={"title": "Falso", "category": "altro", "state": "in_attesa"},
        files={"file": ("finto.pdf", b"non sono un pdf", "application/pdf")},
    )
    assert response.status_code == 409


def test_png_document_is_accepted(logged_client, track, archive_env, png_bytes):
    created = logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={"title": "Scansione", "category": "contratto", "state": "confermato"},
        files={"file": ("scan.png", png_bytes, "image/png")},
    ).json()
    assert created["content_type"] == "image/png"


def test_document_without_a_file_is_allowed(logged_client, track, archive_env):
    """Una pratica si registra prima di avere l'attestato in mano."""
    created = logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={"title": "Contratto", "category": "contratto", "state": "in_attesa"},
    ).json()
    assert created["media_id"] is None and created["filename"] is None


def test_deleting_a_document_frees_the_archive(
    logged_client, db_session, track, archive_env
):
    created = logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={"title": "Da togliere", "category": "altro", "state": "in_attesa"},
        files={"file": ("x.pdf", PDF, "application/pdf")},
    ).json()
    before = archive.capacity(db_session)["used"]

    response = logged_client.request(
        "DELETE",
        f"/api/catalog/documenti/{created['id']}",
        headers=headers(logged_client),
        json={"confirm": True},
    )
    assert response.status_code == 200
    db_session.expire_all()
    assert db_session.get(RightsDocument, created["id"]) is None
    assert archive.capacity(db_session)["used"] < before
    media = db_session.get(TrackMedia, created["media_id"])
    assert not archive.available(media)


def test_documents_cannot_enter_through_the_generic_media_route(
    logged_client, track, archive_env
):
    """Un file senza la sua scheda sarebbe un orfano: la rotta generica lo nega."""
    response = logged_client.post(
        f"/api/catalog/tracks/{track.id}/media",
        headers=headers(logged_client),
        data={"role": "document"},
        files={"file": ("x.pdf", PDF, "application/pdf")},
    )
    assert response.status_code == 409


def test_webp_is_not_a_proof_document(archive_env, tmp_path):
    path = tmp_path / "doc.webp"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=white:s=64x64",
            "-frames:v", "1", "-threads", "1", str(path),
        ],
        check=True,
    )
    with pytest.raises(archive.ArchiveError):
        archive.inspect(path, "document")


def test_deposit_documents_never_reach_a_delivery_package(
    logged_client, db_session, track, archive_env
):
    from app.services import distribution as d

    logged_client.post(
        f"/api/catalog/tracks/{track.id}/documenti",
        headers=headers(logged_client),
        data={"title": "Riservato", "category": "contratto", "state": "confermato"},
        files={"file": ("privato.pdf", PDF, "application/pdf")},
    )
    media = db_session.scalars(
        __import__("sqlalchemy").select(TrackMedia).where(
            TrackMedia.track_id == track.id, TrackMedia.role == "document"
        )
    ).all()
    assert media, "il documento deve esistere in archivio"
    # Il manifest raccoglie solo master, copertina e Canvas: il ruolo
    # `document` non compare fra le sorgenti possibili.
    source = __import__("inspect").getsource(d.snapshot)
    assert '"document"' not in source


def test_track_without_deposit_reads_empty(logged_client, track):
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert detail["documents"] == []
    assert detail["deposit_check"]["complete"] is False
    assert detail["deposit_check"]["dem_total"] is None


def test_new_tab_is_registered(logged_client, track):
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert "depositi" in detail["tab_status"]


def test_results_tab_is_gone_and_labels_are_only_the_two_real_ones(
    logged_client, track
):
    """SIP-0026: una tab senza prospettiva sparisce, "Facoltativo" non e' uno stato."""
    status = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]
    assert "risultati" not in status
    # Ogni sezione di lavoro espone uno stato, compresi documenti,
    # identificativi e promozione; crediti e depositi restano distinti.
    assert set(status) == {
        "dati", "crediti", "file", "copertina", "release", "foto", "video",
        "depositi", "diritti", "documentazione", "identificativi", "promozione",
    }
    assert {state["label"] for state in status.values()} <= {
        "Pronto",
        "Da completare",
    }


def test_documents_codes_and_promotion_report_missing_data(logged_client, track):
    """Le nuove checklist indicano i dati da completare anche dopo la consegna."""
    status = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]
    for tab in ("documentazione", "identificativi", "promozione"):
        assert status[tab] == {"code": "todo", "label": "Da completare"}


def test_images_tab_tracks_the_collection(
    logged_client, db_session, track, user, archive_env
):
    """La raccolta immagini e' propedeutica alla copertina, non un di piu'."""
    import io
    import subprocess

    def status():
        return logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]

    assert status()["foto"]["label"] == "Da completare"

    path = archive_env / "photo.jpg"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=green:s=600x600",
            "-frames:v", "1", "-threads", "1", str(path),
        ],
        check=True,
    )
    archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(path.read_bytes()), "p.jpg"
    )
    db_session.commit()
    assert status()["foto"]["label"] == "Pronto"


def test_video_tab_accepts_a_declared_reason_to_skip_the_canvas(
    logged_client, db_session, track
):
    """Stesso criterio della consegna: o c'e' il Canvas, o si dice perche' no."""

    def status():
        return logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]

    assert status()["video"]["label"] == "Da completare"

    logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        headers=headers(logged_client),
        json={
            "expected_revision": track.catalog_revision,
            "canvas_skip_reason": "Visual in preparazione separata",
        },
    )
    assert status()["video"]["label"] == "Pronto"


def test_deposit_tab_turns_ready_only_when_the_work_is_active(logged_client, track):
    def status():
        return logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"]

    assert status()["depositi"]["label"] == "Da completare"
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={
            "expected_revision": track.catalog_revision,
            "deposit": {"deposit_id": "D", "work_id": "W"},
        },
    )
    # Solo l'ID opera non basta: serve anche la data di attivazione.
    assert status()["depositi"]["label"] == "Da completare"
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/depositi",
        headers=headers(logged_client),
        json={
            "expected_revision": 1,
            "deposit": {
                "deposit_id": "D",
                "work_id": "W",
                "work_activated_on": "2026-09-01",
            },
        },
    )
    assert status()["depositi"]["label"] == "Pronto"


def test_legacy_fields_are_gone_from_the_credits_tab(logged_client, track):
    """`deposit_code` e `deposited` non si scrivono piu' da Crediti e diritti."""
    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        headers=headers(logged_client),
        json={"expected_revision": 0, "deposit_code": "X", "deposited": True},
    )
    assert response.status_code == 422


def test_unauthenticated_requests_are_refused(client, track):
    assert client.get(f"/api/catalog/tracks/{track.id}").status_code == 401
    assert client.post(f"/api/catalog/tracks/{track.id}/documenti").status_code == 401


def test_track_model_is_unchanged_by_documents(db_session, track):
    """I documenti stanno in una tabella propria, non nel brano."""
    assert not hasattr(Track, "documents_json")
    assert db_session.get(Track, track.id).catalog is not None


# ── scaricamento (correzione 2026-09-20) ────────────────────────────────────


def test_a_pdf_keeps_its_extension(logged_client, db_session, user, track, archive_env):
    """Usciva .mp4: l'unica mappa in uso era quella dei formati audio."""
    import io

    from app.services import track_archive as archive

    pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
    media = archive.store(
        db_session, track.id, user.id, "document", io.BytesIO(pdf), "contratto.pdf"
    )
    db_session.commit()
    got = logged_client.get(f"/api/catalog/media/{media.id}/download")
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("application/pdf")
    assert got.headers["content-disposition"].endswith('.pdf"'), got.headers[
        "content-disposition"
    ]
    assert got.content == pdf


def test_every_accepted_type_has_its_own_extension():
    """Un tipo accettato dall'archivio ma non mappato torna a sbagliare nome."""
    from app.services import track_archive as archive

    for mime in ("application/pdf", "image/jpeg", "image/png", "audio/wav", "video/mp4"):
        assert mime in archive.DOWNLOAD_SUFFIXES, mime
