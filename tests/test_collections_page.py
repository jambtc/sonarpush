"""SIP-0057: le raccolte come elenco che si apre."""

from __future__ import annotations

import pytest

from app.models import Track, TrackCollection
from app.services import track_collections
from tests.conftest import _csrf_from


@pytest.fixture
def collection(db_session):
    row = TrackCollection(title="Mia raccolta", description="", revision=1)
    db_session.add(row)
    db_session.commit()
    return row


def _track(db_session, title="Un brano"):
    row = Track(title=title, catalog={})
    db_session.add(row)
    db_session.commit()
    return row


# ── l'elenco ────────────────────────────────────────────────────────────────


def test_the_list_has_no_form(logged_client, collection):
    page = logged_client.get("/raccolte").text
    assert "Mia raccolta" in page
    assert "data-collection-form" not in page
    # Niente selettore di brani: si aggiungono da dove li si vede (SIP-0052).
    assert "data-member-selected" not in page
    assert "data-track-search" not in page


def test_each_row_opens(logged_client, collection):
    page = logged_client.get("/raccolte").text
    assert f'data-collection-toggle="{collection.id}"' in page
    assert 'aria-expanded="false"' in page
    assert f'id="collection-{collection.id}"' in page


def test_the_body_starts_closed(logged_client, collection):
    page = logged_client.get("/raccolte").text
    body = page.split(f'id="collection-{collection.id}"', 1)[1].split(">", 1)[0]
    assert "hidden" in body


def test_the_row_says_how_many_tracks(logged_client, db_session, collection):
    track_collections.add_track(db_session, collection, _track(db_session), 1)
    db_session.commit()
    assert "1 brano" in logged_client.get("/raccolte").text


def test_an_open_row_lists_the_tracks_in_order(logged_client, db_session, collection):
    first = _track(db_session, "Primo")
    second = _track(db_session, "Secondo")
    track_collections.add_track(db_session, collection, first, 1)
    track_collections.add_track(db_session, collection, second, 1)
    db_session.commit()
    page = logged_client.get("/raccolte").text
    body = page.split(f'id="collection-{collection.id}"', 1)[1]
    assert body.index("Primo") < body.index("Secondo")


def test_the_command_to_create_leads_to_its_page(logged_client):
    assert 'href="/raccolte/nuova"' in logged_client.get("/raccolte").text


# ── creare ──────────────────────────────────────────────────────────────────


def test_the_creation_page_asks_only_the_name(logged_client):
    page = logged_client.get("/raccolte/nuova").text
    assert 'name="title"' in page
    for gone in ('name="description"', 'name="cover_media_id"', "data-member-selected"):
        assert gone not in page, gone


def test_a_created_collection_is_empty_and_listed(logged_client, db_session):
    made = logged_client.post(
        "/api/catalog/collections",
        json={
            "title": "Nata ora",
            "description": "",
            "cover_media_id": None,
            "track_ids": [],
            "expected_revision": None,
        },
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert made.status_code == 200, made.text
    assert made.json()["tracks"] == []
    assert "Nata ora" in logged_client.get("/raccolte").text


# ── togliere e riordinare ───────────────────────────────────────────────────


def test_removing_and_reordering_live_on_the_edit_page(
    logged_client, db_session, collection
):
    """L'elenco si ascolta e basta; si mette in ordine altrove (SIP-0091)."""
    track_collections.add_track(db_session, collection, _track(db_session), 1)
    db_session.commit()
    page = logged_client.get("/raccolte").text
    assert "data-remove-track" not in page
    assert "data-move=" not in page
    edit = logged_client.get(f"/raccolte/{collection.id}/modifica").text
    assert "data-remove-track" in edit
    assert 'data-move="up"' in edit


def test_a_track_without_audio_says_so(logged_client, db_session, collection):
    track_collections.add_track(db_session, collection, _track(db_session), 1)
    db_session.commit()
    page = logged_client.get("/raccolte").text
    assert "Nessun audio" in page


# ── modale playlist ─────────────────────────────────────────────────────────


def test_playlist_command_has_an_explicit_label(logged_client, db_session):
    _track(db_session)
    page = logged_client.get("/").text
    assert 'data-playlist-title="Un brano"' in page
    assert "Aggiungi alla playlist" in page
    assert 'aria-haspopup="dialog"' in page


def test_the_menu_no_longer_creates_a_playlist():
    from pathlib import Path

    script = Path("app/static/playlist-menu.js").read_text()
    assert "Nuova playlist" not in script
    assert "dialog.showModal()" in script
    assert "Rimuovi" in script
    assert "innerHTML" not in script


def test_collections_do_not_mix_playlists_with_distribution(logged_client, collection):
    page = logged_client.get("/raccolte").text
    assert "Album ed EP" not in page
    assert "Distribuzione" not in page
    assert "Playlist private" in page


def test_the_creation_page_does_not_break_without_a_player(logged_client):
    """Lo script si fermava sul riproduttore, che li' non c'e', e i comandi

    sopra restavano senza ascoltatore.
    """
    from pathlib import Path

    page = logged_client.get("/raccolte/nuova").text
    assert 'id="collection-audio"' not in page
    script = Path("frontend/track-rows.js").read_text()
    assert "if (!audio) return null" in script


def test_the_creation_form_has_no_other_fields(logged_client):
    import re

    page = logged_client.get("/raccolte/nuova").text
    form = page.split("data-collection-form", 1)[1].split("</form>", 1)[0]
    names = re.findall(r'name="(\w+)"', form)
    assert names == ["title"], names
