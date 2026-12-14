"""API di brani e testi, con la pagina Archivio (SIP-0014).

Erano i test del percorso guidato, rimosso da SIP-0045: restano quelli delle
API che il percorso usava e che la scheda usa ancora.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Asset,
    AssetKind,
    AssetState,
    Campaign,
    ContentDraft,
    JobState,
    Platform,
    Track,
)
from tests.conftest import _csrf_from


@pytest.fixture
def track(db_session: Session) -> Track:
    entry = Track(title="Primo Sole")
    db_session.add(entry)
    db_session.commit()
    return entry


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mantiene i file creati dal test dentro la sua directory."""
    monkeypatch.setattr(get_settings(), "sp_vault_path", str(tmp_path / "vault"))


def _master(session: Session, track_id: int, purged: bool = False) -> Asset:
    path = Path(get_settings().sp_vault_path) / f"{uuid.uuid4().hex}.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"test audio")
    asset = Asset(
        track_id=track_id,
        original_filename="master.wav",
        content_type="audio/wav",
        size_bytes=100,
        sha256="b" * 64,
        storage_path=None if purged else str(path),
        kind=AssetKind.SOURCE,
        state=AssetState.PURGED if purged else AssetState.UPLOADED,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    session.add(asset)
    session.commit()
    return asset


def _rendered(session: Session, draft: ContentDraft, master: Asset) -> Asset:
    path = Path(master.storage_path).with_suffix(".mp4")
    path.write_bytes(b"test video")
    asset = Asset(track_id=master.track_id, original_filename="clip.mp4",
                  content_type="video/mp4", size_bytes=10, sha256="c" * 64,
                  storage_path=str(path), kind=AssetKind.DERIVED,
                  derived_from_id=master.id, state=AssetState.UPLOADED,
                  expires_at=master.expires_at)
    session.add(asset)
    session.flush()
    draft.clip_asset_id = asset.id
    draft.clip_state = JobState.DONE
    draft.clip_hook = draft.hook
    draft.clip_hook_position = draft.hook_position
    return asset


def _campaign_with_drafts(
    session: Session, track_id: int, count: int = 2
) -> Campaign:
    campaign = Campaign(track_id=track_id, name="Lancio", state=JobState.DONE)
    session.add(campaign)
    session.flush()
    for index in range(count):
        session.add(
            ContentDraft(
                campaign_id=campaign.id,
                platform=Platform.TIKTOK,
                hook=f"hook {index}",
                caption="caption",
                generated_by="template",
                approved=False,
            )
        )
    session.commit()
    return campaign


# ── sequenza ───────────────────────────────────────────────────────────────


# ── ripartenza ─────────────────────────────────────────────────────────────


# ── ritorno indietro ───────────────────────────────────────────────────────


def test_patch_corrects_the_title(
    logged_client: TestClient, db_session: Session, track: Track
):
    token = _csrf_from(
        logged_client.get(f"/?track={track.id}").text.replace(
            "csrf-token", "csrf_token"
        )
    )
    response = logged_client.patch(
        f"/api/tracks/{track.id}",
        headers={"x-csrf-token": token},
        json={"title": "Primo Sole (corretto)"},
    )

    assert response.status_code == 200
    db_session.expire_all()
    assert db_session.get(Track, track.id).title == "Primo Sole (corretto)"


def test_patch_does_not_create_a_duplicate(
    logged_client: TestClient, db_session: Session, track: Track
):
    token = _csrf_from(
        logged_client.get(f"/?track={track.id}").text.replace(
            "csrf-token", "csrf_token"
        )
    )
    logged_client.patch(
        f"/api/tracks/{track.id}",
        headers={"x-csrf-token": token},
        json={"title": "Nome giusto"},
    )

    assert db_session.query(Track).count() == 1


def test_patch_leaves_untouched_fields_alone(
    logged_client: TestClient, db_session: Session, track: Track
):
    track.spotify_ref_id = "3izj25sHSPKcTISPmogKhf"
    track.spotify_ref_type = "album"
    db_session.commit()

    token = _csrf_from(
        logged_client.get(f"/?track={track.id}").text.replace(
            "csrf-token", "csrf_token"
        )
    )
    logged_client.patch(
        f"/api/tracks/{track.id}",
        headers={"x-csrf-token": token},
        json={"title": "Solo il titolo"},
    )

    db_session.expire_all()
    updated = db_session.get(Track, track.id)
    # Correggere un refuso nel titolo non deve cancellare il link Spotify.
    assert updated.title == "Solo il titolo"
    assert updated.spotify_ref_id == "3izj25sHSPKcTISPmogKhf"
    assert updated.spotify_ref_type == "album"


def test_patch_can_clear_the_link_explicitly(
    logged_client: TestClient, db_session: Session, track: Track
):
    track.spotify_ref_id = "3izj25sHSPKcTISPmogKhf"
    track.spotify_ref_type = "album"
    db_session.commit()

    token = _csrf_from(
        logged_client.get(f"/?track={track.id}").text.replace(
            "csrf-token", "csrf_token"
        )
    )
    logged_client.patch(
        f"/api/tracks/{track.id}",
        headers={"x-csrf-token": token},
        json={"spotify_url": None},
    )

    db_session.expire_all()
    # `null` esplicito e' diverso da "campo non nominato".
    assert db_session.get(Track, track.id).spotify_ref_id is None


def test_patch_requires_csrf(logged_client: TestClient, track: Track):
    response = logged_client.patch(
        f"/api/tracks/{track.id}", json={"title": "x"}
    )

    assert response.status_code == 400


def test_patch_rejects_a_bad_spotify_link(logged_client: TestClient, track: Track):
    token = _csrf_from(
        logged_client.get(f"/?track={track.id}").text.replace(
            "csrf-token", "csrf_token"
        )
    )
    response = logged_client.patch(
        f"/api/tracks/{track.id}",
        headers={"x-csrf-token": token},
        json={"title": "x", "spotify_url": "https://esempio.test/x"},
    )

    assert response.status_code == 400


# ── modifica dei testi ─────────────────────────────────────────────────────


def _token(client: TestClient, track_id: int) -> str:
    return _csrf_from(
        client.get(f"/?track={track_id}").text.replace("csrf-token", "csrf_token")
    )


# ── pagine ─────────────────────────────────────────────────────────────────


def test_archive_page_requires_a_session(client: TestClient):
    response = client.get("/archivio", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_archive_page_renders(logged_client: TestClient, track: Track):
    response = logged_client.get("/archivio")

    assert response.status_code == 200
    assert "Primo Sole" in response.text



def test_the_archive_lists_texts_without_a_destination(
    logged_client: TestClient, db_session: Session, track: Track
):
    """Da SIP-0008 un testo puo' non averne una: la pagina non deve cadere."""
    campaign = Campaign(track_id=track.id, name="Testo", state=JobState.DONE)
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        ContentDraft(
            campaign_id=campaign.id,
            platform=None,
            hook="Senza destinazione",
            caption="c",
            generated_by="template",
        )
    )
    db_session.commit()
    page = logged_client.get("/archivio")
    assert page.status_code == 200
    assert "Senza destinazione" in page.text
    assert "nessuna" in page.text


def test_the_archive_no_longer_offers_the_removed_flow(
    logged_client: TestClient, track: Track
):
    assert "/lavorazione" not in logged_client.get("/archivio").text
