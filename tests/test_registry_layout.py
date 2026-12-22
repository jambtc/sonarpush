"""SIP-0090: registries and playlists share the track list shell."""

from __future__ import annotations

import pytest

from app.models import ArtistProfile, BusinessParty, TrackCollection


@pytest.fixture
def records(db_session):
    artist = ArtistProfile(name='<i onclick="x()">Duo</i>', name_key="duo")
    party = BusinessParty(name="<b>Ama</b> Records", name_key="ama", is_label=True)
    collection = TrackCollection(title="Notte")
    db_session.add_all([artist, party, collection])
    db_session.commit()
    return artist, party, collection


def _menu(page: str) -> str:
    return page.split('<nav class="list-menu"', 1)[1].split("</nav>", 1)[0]


def _current(menu: str) -> str:
    """The menu entry marked as current, with its marker value."""
    marked = [item for item in menu.split("<li>") if "aria-current" in item]
    assert len(marked) == 1, marked
    return marked[0]


def _pages(artist, party):
    return [
        ("/artisti", 'href="/artisti"', "page"),
        ("/artisti/nuovo", 'href="/artisti"', "true"),
        (f"/artisti/{artist.id}", 'href="/artisti"', "true"),
        ("/anagrafiche/etichette", 'href="/anagrafiche/etichette"', "page"),
        ("/anagrafiche/etichette/nuovo", 'href="/anagrafiche/etichette"', "true"),
        (f"/anagrafiche/etichette/{party.id}", 'href="/anagrafiche/etichette"', "true"),
        ("/anagrafiche/distributori", 'href="/anagrafiche/distributori"', "page"),
        ("/anagrafiche/enti", 'href="/anagrafiche/enti"', "page"),
        ("/raccolte/nuova", 'href="/raccolte/nuova"', "page"),
    ]


def test_every_registry_page_has_the_menu_with_its_section_marked(logged_client, records):
    artist, party, collection = records
    for path, href, marker in _pages(artist, party):
        page = logged_client.get(path)
        assert page.status_code == 200, path
        menu = _menu(page.text)
        entry = _current(menu)
        assert href in entry, path
        assert f'aria-current="{marker}"' in entry, path
        # The playlists are in the menu on every page.
        assert f'href="/raccolte#collection-{collection.id}"' in menu, path


def test_no_registry_page_keeps_the_old_header(logged_client, records):
    artist, party, _ = records
    paths = [path for path, _, _ in _pages(artist, party)] + ["/raccolte"]
    for path in paths:
        page = logged_client.get(path).text
        assert "app-topbar" not in page, path
        assert "Torna all'elenco" not in page, path
        assert 'class="catalog-head"' in page, path


@pytest.mark.parametrize(
    "path_of,crumb",
    [
        (lambda a, p: "/artisti/nuovo", '<a href="/artisti">Artisti</a>'),
        (lambda a, p: f"/artisti/{a.id}", '<a href="/artisti">Artisti</a>'),
        (
            lambda a, p: "/anagrafiche/etichette/nuovo",
            '<a href="/anagrafiche/etichette">Etichette</a>',
        ),
        (
            lambda a, p: f"/anagrafiche/etichette/{p.id}",
            '<a href="/anagrafiche/etichette">Etichette</a>',
        ),
        (lambda a, p: "/raccolte/nuova", '<a href="/raccolte">Playlist</a>'),
    ],
)
def test_new_and_detail_pages_lead_back_with_a_breadcrumb(
    logged_client, records, path_of, crumb
):
    artist, party, _ = records
    page = logged_client.get(path_of(artist, party)).text
    crumbs = page.split('<nav class="crumbs"', 1)[1].split("</nav>", 1)[0]
    assert crumb in crumbs


def test_index_pages_list_rows_with_escaped_names(logged_client, records):
    artist, party, _ = records
    artists = logged_client.get("/artisti").text
    assert 'class="registry-rows"' in artists
    assert f'<a class="registry-row-link" href="/artisti/{artist.id}">' in artists
    assert '<i onclick="x()">' not in artists
    assert "&lt;i onclick=" in artists
    labels = logged_client.get("/anagrafiche/etichette").text
    assert f'href="/anagrafiche/etichette/{party.id}"' in labels
    assert "<b>Ama</b>" not in labels


def test_the_detail_page_keeps_its_edit_button(logged_client, records):
    artist, party, _ = records
    assert "data-artist-edit" in logged_client.get(f"/artisti/{artist.id}").text
    page = logged_client.get(f"/anagrafiche/etichette/{party.id}").text
    assert "data-party-edit" in page
