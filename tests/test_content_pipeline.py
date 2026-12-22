"""Pipeline di campagna ed esportazione degli asset derivati (SIP-0008)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agents import llm as llm_module
from app.config import get_settings
from app.models import (
    Asset,
    AssetKind,
    AssetState,
    AuditEvent,
    Campaign,
    JobState,
    Track,
)
from app.services import content_pipeline
from tests.conftest import _csrf_from


@pytest.fixture(autouse=True)
def offline_llm(monkeypatch):
    """Nessun test di pipeline deve dipendere da un modello raggiungibile."""
    monkeypatch.setenv("SP_LLM_ENABLED", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def campaign(db_session: Session) -> Campaign:
    track = Track(title="Il Mio Brano", smartlink_url="https://ffm.to/brano")
    db_session.add(track)
    db_session.flush()

    entry = Campaign(
        track_id=track.id,
        name="Lancio",
        brief="tono notturno",
        state=JobState.PENDING,
    )
    db_session.add(entry)
    db_session.commit()
    return entry


def _asset(session: Session, kind: AssetKind, path: str | None = "/vault/x.mp4") -> Asset:
    asset = Asset(
        original_filename="x.mp4",
        content_type="video/mp4",
        size_bytes=10,
        sha256="a" * 64,
        storage_path=path,
        kind=kind,
        state=AssetState.UPLOADED,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    session.add(asset)
    session.commit()
    return asset


# ── generazione draft ──────────────────────────────────────────────────────


def test_generate_drafts_writes_one_text_without_a_destination(
    db_session: Session, campaign: Campaign
):
    """Un testo che vale ovunque non ne ha una (SIP-0008, 2026-09-21)."""
    drafts = content_pipeline.generate_drafts(db_session, campaign.id)
    db_session.commit()

    assert drafts
    assert {draft.platform for draft in drafts} == {None}


def test_generated_drafts_are_never_pre_approved(
    db_session: Session, campaign: Campaign
):
    drafts = content_pipeline.generate_drafts(db_session, campaign.id)

    # SIP-0012: nessun contenuto e' pubblicabile senza revisione esplicita.
    assert drafts
    assert all(draft.approved is False for draft in drafts)


def test_generated_drafts_record_their_source(
    db_session: Session, campaign: Campaign
):
    drafts = content_pipeline.generate_drafts(db_session, campaign.id)

    # LLM spento dalla fixture: devono risultare da template, non da modello.
    assert all(draft.generated_by == "template" for draft in drafts)


def test_generate_drafts_uses_the_track_smartlink(
    db_session: Session, campaign: Campaign
):
    drafts = content_pipeline.generate_drafts(db_session, campaign.id)

    assert any("https://ffm.to/brano" in (draft.caption or "") for draft in drafts)


def test_generate_drafts_writes_an_audit_event(
    db_session: Session, campaign: Campaign, caplog
):
    """Evento di routine: va nel log dell'app, non nel database (SIP-0087)."""
    with caplog.at_level("INFO", logger="sonarpush.audit"):
        content_pipeline.generate_drafts(db_session, campaign.id)
        db_session.commit()

    assert "kind=content.generated" in caplog.text
    kinds = [event.kind for event in db_session.query(AuditEvent).all()]
    assert "content.generated" not in kinds


def test_generate_drafts_rejects_an_unknown_campaign(db_session: Session):
    with pytest.raises(content_pipeline.PipelineError):
        content_pipeline.generate_drafts(db_session, 9999)


def test_variant_count_follows_configuration(
    db_session: Session, campaign: Campaign, monkeypatch
):
    monkeypatch.setenv("SP_CONTENT_VARIANTS", "2")
    get_settings.cache_clear()

    drafts = content_pipeline.generate_drafts(db_session, campaign.id)

    # Non piu' moltiplicato per il numero di destinazioni: non ce ne sono.
    assert len(drafts) == 2


def test_the_configured_platforms_no_longer_multiply_the_texts(
    db_session: Session, campaign: Campaign, monkeypatch
):
    monkeypatch.setenv("SP_CONTENT_PLATFORMS", "tiktok,myspace,youtube")
    monkeypatch.setenv("SP_CONTENT_VARIANTS", "1")
    get_settings.cache_clear()

    assert len(content_pipeline.generate_drafts(db_session, campaign.id)) == 1


# ── esportazione ───────────────────────────────────────────────────────────


def test_source_assets_are_never_exportable(
    logged_client: TestClient, db_session: Session
):
    source = _asset(db_session, AssetKind.SOURCE)

    response = logged_client.get(f"/api/assets/{source.id}/export")

    # E' il cuore di SIP-0005: un master caricato non esce dal sistema.
    assert response.status_code == 403


def test_purged_derived_asset_cannot_be_exported(
    logged_client: TestClient, db_session: Session
):
    derived = _asset(db_session, AssetKind.DERIVED, path=None)

    assert logged_client.get(f"/api/assets/{derived.id}/export").status_code == 410


def test_export_requires_a_session(client: TestClient, db_session: Session):
    derived = _asset(db_session, AssetKind.DERIVED)

    assert client.get(f"/api/assets/{derived.id}/export").status_code == 401


def test_asset_payload_exposes_the_kind(
    logged_client: TestClient, db_session: Session
):
    derived = _asset(db_session, AssetKind.DERIVED)

    payload = logged_client.get(f"/api/assets/{derived.id}").json()

    assert payload["kind"] == "derived"


# ── rotte di campagna ──────────────────────────────────────────────────────


def test_campaign_routes_require_a_session(client: TestClient):
    assert client.get("/api/tracks").status_code == 401


def test_artwork_route_404s_without_a_cover(
    logged_client: TestClient, db_session: Session, campaign: Campaign
):
    assert (
        logged_client.get(f"/api/tracks/{campaign.track_id}/artwork").status_code
        == 404
    )


def test_artwork_route_410s_when_the_file_vanished(
    logged_client: TestClient, db_session: Session, campaign: Campaign
):
    track = db_session.get(Track, campaign.track_id)
    track.artwork_path = "/artwork/non-esiste.jpg"
    db_session.commit()

    # La riga punta a un file che non c'e' piu': 410, non 500.
    assert (
        logged_client.get(f"/api/tracks/{track.id}/artwork").status_code == 410
    )


def test_artwork_route_requires_a_session(client: TestClient, campaign: Campaign):
    assert client.get(f"/api/tracks/{campaign.track_id}/artwork").status_code == 401


def test_spotify_track_link_is_normalised_on_create(
    logged_client: TestClient, db_session: Session
):
    token = _csrf_from(logged_client.get("/").text.replace("csrf-token", "csrf_token"))
    response = logged_client.post(
        "/api/tracks",
        headers={"x-csrf-token": token},
        json={
            "title": "Con link",
            "spotify_url": "https://open.spotify.com/intl-it/track/"
            "4cOdK2wGLETKBW3PvgPWqT?si=abc",
        },
    )

    assert response.status_code == 200
    assert response.json()["spotify_ref_id"] == "4cOdK2wGLETKBW3PvgPWqT"
    assert response.json()["spotify_ref_type"] == "track"


def test_single_album_link_is_accepted(
    logged_client: TestClient, db_session: Session
):
    token = _csrf_from(logged_client.get("/").text.replace("csrf-token", "csrf_token"))
    response = logged_client.post(
        "/api/tracks",
        headers={"x-csrf-token": token},
        json={
            "title": "Il mio singolo",
            "spotify_url": "https://open.spotify.com/intl-it/album/"
            "3izj25sHSPKcTISPmogKhf?si=BmRugPQZTMGyyT9TRWOo5w",
        },
    )

    # Chi pubblica singoli ha in mano un link `/album/`: rifiutarlo bloccava
    # il caso normale.
    assert response.status_code == 200
    assert response.json()["spotify_ref_type"] == "album"
    assert (
        response.json()["spotify_url"]
        == "https://open.spotify.com/album/3izj25sHSPKcTISPmogKhf"
    )


def test_spotify_link_becomes_the_call_to_action(
    logged_client: TestClient, db_session: Session
):
    track = Track(
        title="Senza smart link",
        spotify_ref_id="3izj25sHSPKcTISPmogKhf",
        spotify_ref_type="album",
    )
    db_session.add(track)
    db_session.flush()
    entry = Campaign(track_id=track.id, name="Lancio", state=JobState.PENDING)
    db_session.add(entry)
    db_session.commit()

    drafts = content_pipeline.generate_drafts(db_session, entry.id)

    # Senza smart link DistroKid la caption deve comunque dire dove ascoltare.
    assert any(
        "open.spotify.com/album/3izj25sHSPKcTISPmogKhf" in (draft.caption or "")
        for draft in drafts
    )


def test_bad_spotify_link_is_rejected(logged_client: TestClient):
    token = _csrf_from(logged_client.get("/").text.replace("csrf-token", "csrf_token"))
    response = logged_client.post(
        "/api/tracks",
        headers={"x-csrf-token": token},
        json={"title": "Con link rotto", "spotify_url": "https://esempio.test/x"},
    )

    # Meglio un errore esplicito che salvare silenziosamente un brano senza
    # id, lasciando credere che il link sia stato accettato.
    assert response.status_code == 400


def test_no_http_request_leaves_the_process_when_llm_disabled(
    db_session: Session, campaign: Campaign, monkeypatch
):
    """Il master switch deve fermare il traffico, non solo l'uso del risultato.

    Si intercetta `httpx.post`, non `llm_generate`: sostituire quest'ultimo
    rimuoverebbe proprio il controllo che si vuole verificare.
    """
    calls: list[str] = []

    def spy(*args, **kwargs):
        calls.append(str(args))
        raise AssertionError("nessuna richiesta doveva partire")

    monkeypatch.setattr(llm_module.httpx, "post", spy)

    drafts = content_pipeline.generate_drafts(db_session, campaign.id)

    assert calls == []
    assert drafts


def test_one_text_is_written_per_request_by_default(
    db_session: Session, campaign: Campaign, monkeypatch
):
    """Tre proposte servivano a sceglierne una fra quattro destinazioni."""
    monkeypatch.delenv("SP_CONTENT_VARIANTS", raising=False)
    get_settings.cache_clear()

    assert len(content_pipeline.generate_drafts(db_session, campaign.id)) == 1
