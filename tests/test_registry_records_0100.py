"""SIP-0100: registry pages read as rows, with one-column forms."""

from __future__ import annotations

import pytest

from app.models import ArtistProfile, BusinessParty, Track


@pytest.fixture
def party(db_session):
    row = BusinessParty(
        name="Ama Records",
        name_key="ama records",
        is_label=True,
        website="https://ama.example",
    )
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def artist(db_session):
    row = ArtistProfile(
        name="Chi Suona",
        name_key="chi suona",
        links={"spotify": "https://open.spotify.com/artist/y"},
    )
    db_session.add(row)
    db_session.commit()
    return row


def _read(page: str, marker: str) -> str:
    return page.split(marker, 1)[1].split("</section>", 1)[0]


def test_the_party_page_reads_as_rows_without_repeating_the_name(logged_client, party):
    page = logged_client.get(f"/anagrafiche/etichette/{party.id}").text
    read = _read(page, "data-party-read")
    assert 'class="record-facts"' in read
    assert "<dt>Nome</dt>" not in read
    assert '<span class="record-chip">' in read
    assert 'href="https://ama.example"' in read
    assert "artist-facts" not in page
    assert 'class="panel' not in read


def test_delete_sits_apart_and_names_what_it_deletes(logged_client, party):
    read = _read(
        logged_client.get(f"/anagrafiche/etichette/{party.id}").text, "data-party-read"
    )
    danger = read.split('class="record-danger"', 1)[1]
    assert 'aria-label="Elimina Ama Records"' in danger
    assert f'data-delete-party="{party.id}"' in danger
    assert "Nessun brano lo usa" in danger
    assert "disabled" not in danger.split("data-delete-party", 1)[1].split(">", 1)[0]


def test_a_used_artist_cannot_be_deleted_and_says_so(logged_client, db_session, artist):
    db_session.add(Track(title="Uno", catalog={}, artist_profile_id=artist.id))
    db_session.commit()
    read = _read(logged_client.get(f"/artisti/{artist.id}").text, "data-artist-read")
    assert "Usato da 1 brano: non si elimina." in read
    assert "disabled" in read.split("data-delete-artist", 1)[1].split(">", 1)[0]
    assert "<dt>Spotify</dt>" in read


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        ("/anagrafiche/etichette/nuovo", "data-party-form"),
        ("/artisti/nuovo", "data-artist-form"),
    ],
)
def test_new_pages_use_the_one_column_form(logged_client, path, marker):
    page = logged_client.get(path).text
    form = page.split(marker, 1)[0].rsplit("<form", 1)[1]
    assert "record-form" in form
    assert 'class="record-actions"' in page
    assert 'class="panel"' not in page


def test_the_editor_keeps_the_form_hidden_until_asked(logged_client, party):
    page = logged_client.get(f"/anagrafiche/etichette/{party.id}").text
    editor = page.split("data-party-editor", 1)[1].split(">", 1)[0]
    assert "hidden" in editor
    assert 'class="record-choices"' in page


def test_lists_count_their_entries(logged_client, party, artist):
    assert "1 soggetto · " in logged_client.get("/anagrafiche/etichette").text
    assert "1 profilo · " in logged_client.get("/artisti").text


def test_hidden_records_stay_hidden():
    from pathlib import Path

    css = Path("frontend/styles/app.css").read_text()
    assert ".record[hidden] { display: none; }" in css
