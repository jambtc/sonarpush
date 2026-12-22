"""SIP-0095: tracks saved on the phone, usable offline; cleared on sign out."""

from __future__ import annotations

from pathlib import Path


def test_the_page_opens_without_logging_in_and_shows_no_server_data(client):
    response = client.get("/scaricati", follow_redirects=False)
    assert response.status_code == 200
    page = response.text
    assert 'id="saved-tracks"' in page
    assert "data-track-rows" in page
    # Nothing tied to an account: the rows come from the phone.
    assert 'name="csrf-token"' not in page
    assert 'action="/logout"' not in page
    assert "data-track-row=" not in page


def test_the_page_has_the_full_player_and_its_labels(client):
    page = client.get("/scaricati").text
    player = page.split("data-list-player", 1)[1].split("</aside>", 1)[0]
    for control in ("data-player-previous", "data-player-next", "data-player-repeat"):
        assert control in player, control
    assert 'data-label-remove="Togli {title} dal telefono"' in page
    assert 'data-label-many="{count} brani salvati sul telefono"' in page
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert '<script src="/static/pwa.js" defer></script>' in page


def test_both_menus_lead_to_the_saved_tracks(logged_client, db_session):
    from app.models import Track

    db_session.add(Track(title="Uno", catalog={}))
    db_session.commit()
    page = logged_client.get("/").text
    menu = page.split('<nav class="list-menu"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/scaricati"' in menu
    sheet = page.split('id="sheet-menu"', 1)[1].split("</dialog>", 1)[0]
    assert 'href="/scaricati"' in sheet


def test_the_service_worker_keeps_the_page_and_points_to_it_offline():
    script = Path("app/static/sw.js").read_text()
    assert "const SAVED_PAGE = '/scaricati';" in script
    assert '<a href="/scaricati"' in script
    assert "self.addEventListener('install', event => {" in script


def test_signing_out_clears_the_saved_tracks_first():
    module = Path("frontend/offline.js").read_text()
    assert 'form[action="/logout"]' in module
    main = Path("frontend/main.js").read_text()
    assert "initLogoutCleanup()" in main
    assert "initSavedTracks(document.querySelector('#saved-tracks'))" in main
