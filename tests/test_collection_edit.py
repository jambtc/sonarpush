"""SIP-0091: playlists are for listening, editing has its own page."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import Track, TrackCollection
from app.services import track_collections


@pytest.fixture
def collection(db_session):
    row = TrackCollection(title='<b onclick="x()">Notte</b>', description="", revision=3)
    db_session.add(row)
    db_session.commit()
    for title in ("Primo", "Secondo"):
        track = Track(title=title, catalog={})
        db_session.add(track)
        db_session.commit()
        track_collections.add_track(db_session, row, track, 1)
    db_session.commit()
    return row


def _row(page: str, collection_id: int) -> str:
    marker = f'data-collection-toggle="{collection_id}"'
    return page.split(marker, 1)[1].split("collection-row-body", 1)[0]


def test_the_list_has_no_editing_commands(logged_client, collection):
    page = logged_client.get("/raccolte").text
    for gone in ("data-move=", "data-remove-track", "data-delete=", "queue-delete"):
        assert gone not in page, gone


def test_each_row_leads_to_its_edit_page(logged_client, collection):
    row = _row(logged_client.get("/raccolte").text, collection.id)
    assert f'href="/raccolte/{collection.id}/modifica"' in row
    assert "icons.svg#more" in row


def test_play_appears_only_when_a_track_has_audio(logged_client, collection):
    # The fixture tracks have no master, so there is nothing to start.
    row = _row(logged_client.get("/raccolte").text, collection.id)
    assert "data-collection-play" not in row


def test_play_starts_the_first_playable_track():
    script = Path("app/static/collections.js").read_text()
    assert "[data-collection-play]" in script
    assert "[data-play-url]:not([disabled])" in script


def test_the_edit_page_has_name_order_and_delete(logged_client, db_session, collection):
    page = logged_client.get(f"/raccolte/{collection.id}/modifica").text
    db_session.refresh(collection)
    assert "data-collection-rename" in page
    assert f'data-collection-id="{collection.id}"' in page
    # The save is checked against this revision, never overwritten blindly.
    assert f'data-revision="{collection.revision}"' in page
    assert f'data-delete="{collection.id}"' in page
    assert page.index("Primo") < page.index("Secondo")
    # The first track cannot go up, the last cannot go down.
    assert page.count("disabled") >= 2


def test_the_edit_page_does_not_play(logged_client, collection):
    page = logged_client.get(f"/raccolte/{collection.id}/modifica").text
    assert "data-play-queue" not in page
    assert "data-list-player" not in page


def test_the_edit_page_escapes_the_title(logged_client, collection):
    page = logged_client.get(f"/raccolte/{collection.id}/modifica").text
    assert '<b onclick="x()">' not in page
    assert "&lt;b onclick=" in page


def test_the_edit_page_leads_back_to_the_playlist(logged_client, collection):
    page = logged_client.get(f"/raccolte/{collection.id}/modifica").text
    crumbs = page.split('<nav class="crumbs"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/raccolte"' in crumbs
    assert f'href="/raccolte#collection-{collection.id}"' in crumbs
    assert '<nav class="list-menu"' in page


def test_a_missing_playlist_has_no_edit_page(logged_client):
    assert logged_client.get("/raccolte/999999/modifica").status_code == 404


def test_the_edit_page_needs_a_login(client, collection):
    response = client.get(f"/raccolte/{collection.id}/modifica", follow_redirects=False)
    assert response.status_code in (302, 303, 401)


def test_deleting_returns_to_the_list():
    script = Path("app/static/collections.js").read_text()
    assert "window.location.href = '/raccolte'" in script
