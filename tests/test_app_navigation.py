"""SIP-0085: no sidebar, a top bar everywhere and the menu in the track list."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import Track, TrackCollection, TrackCollectionItem

PAGES = ["/", "/raccolte", "/artisti", "/anagrafiche/etichette"]


def _bar(page: str) -> str:
    return page.split('<header class="app-bar">', 1)[1].split("</header>", 1)[0]


@pytest.mark.parametrize("path", PAGES)
def test_no_page_has_the_sidebar(logged_client, path):
    response = logged_client.get(path)
    assert response.status_code == 200
    page = response.text
    assert "app-sidebar" not in page
    assert "data-sidebar-toggle" not in page
    assert '<header class="app-bar">' in page


def test_bar_signs_out_with_csrf_and_keeps_install_hidden(logged_client):
    bar = _bar(logged_client.get("/raccolte").text)
    assert '<form action="/logout" method="post">' in bar
    assert 'name="csrf_token" value="' in bar
    assert ">Esci</span>" in bar
    entry = bar.split('id="pwa-install"', 1)[1].split(">", 1)[0]
    assert "hidden" in entry


def test_back_to_tracks_only_outside_the_list(logged_client):
    assert "app-back" not in _bar(logged_client.get("/").text)
    bar = _bar(logged_client.get("/raccolte").text)
    assert '<a class="app-back" href="/">' in bar
    assert "Brani</a>" in bar


def test_list_menu_reaches_every_section(logged_client):
    page = logged_client.get("/").text
    menu = page.split('<nav class="list-menu"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/" aria-current="page"' in menu
    for href, label in [
        ("/raccolte/nuova", "Nuova playlist"),
        ("/artisti", "Artisti"),
        ("/anagrafiche/etichette", "Etichette"),
        ("/anagrafiche/distributori", "Distributori"),
        ("/anagrafiche/enti", "Enti di deposito"),
    ]:
        assert f'href="{href}"' in menu
        assert f'<span class="name">{label}</span>' in menu


@pytest.mark.parametrize("path", PAGES)
def test_no_archive_and_no_quick_search(logged_client, path):
    """SIP-0087: Archivio e ricerca rapida escono dal prodotto."""
    page = logged_client.get(path).text
    assert 'href="/archivio"' not in page
    assert "command-palette" not in page


def test_the_dossier_has_no_quick_search(logged_client, db_session):
    track = Track(title="Scheda", catalog={})
    db_session.add(track)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    assert "command-palette" not in page
    assert 'href="/archivio"' not in page


def test_list_menu_lists_playlists_with_count_and_escaped_title(
    logged_client, db_session
):
    track = Track(title="Nella playlist", catalog={})
    collection = TrackCollection(title='<b onclick="x()">Notte</b>')
    db_session.add_all([track, collection])
    db_session.flush()
    db_session.add(
        TrackCollectionItem(collection_id=collection.id, track_id=track.id, position=1)
    )
    db_session.commit()

    menu = (
        logged_client.get("/")
        .text.split('<nav class="list-menu"', 1)[1]
        .split("</nav>", 1)[0]
    )

    assert f'href="/raccolte#collection-{collection.id}"' in menu
    assert '<b onclick="x()">' not in menu
    assert "&lt;b onclick=" in menu
    item = menu.split(f"#collection-{collection.id}", 1)[1].split("</a>", 1)[0]
    assert '<span class="count">1</span>' in item


def test_collections_page_opens_the_addressed_collection():
    script = Path("app/static/collections.js").read_text(encoding="utf-8")
    assert "#collection-" in script
    assert "data-collection-toggle" in script
