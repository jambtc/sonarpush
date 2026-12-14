"""SIP-0053: un artista, una pagina."""

from __future__ import annotations

import pytest

from app.models import ArtistProfile, Track
from tests.conftest import _csrf_from


@pytest.fixture
def profile(db_session):
    row = ArtistProfile(
        name="Chi Canta",
        name_key="chi canta",
        existing_on_stores=True,
        links={"spotify": "https://open.spotify.com/artist/x"},
        notes="una nota",
    )
    db_session.add(row)
    db_session.commit()
    return row


# ── l'elenco ────────────────────────────────────────────────────────────────


def test_the_list_is_a_list(logged_client, profile):
    """Con quattro profili erano cinque moduli aperti nella stessa pagina."""
    page = logged_client.get("/artisti").text
    assert "Chi Canta" in page
    assert "data-artist-form" not in page
    assert "<textarea" not in page
    assert '<input name="name"' not in page


def test_the_name_leads_to_its_page(logged_client, profile):
    page = logged_client.get("/artisti").text
    assert f'href="/artisti/{profile.id}"' in page


def test_the_list_says_how_many_tracks(logged_client, db_session, profile):
    db_session.add(Track(title="Suo", catalog={}, artist_profile_id=profile.id))
    db_session.commit()
    assert "1 brano" in logged_client.get("/artisti").text


def test_the_command_leads_to_its_own_page(logged_client):
    assert 'href="/artisti/nuovo"' in logged_client.get("/artisti").text


# ── creare ──────────────────────────────────────────────────────────────────


def test_the_creation_page_has_the_form(logged_client):
    page = logged_client.get("/artisti/nuovo").text
    assert "data-artist-form" in page
    assert 'name="link_spotify"' in page
    # Nasce vuoto: non e' la modifica di qualcosa.
    assert 'data-profile-id' not in page


def test_a_created_profile_appears_in_the_list(logged_client):
    made = logged_client.post(
        "/api/catalog/artists",
        json={"name": "Nato Ora", "links": {}},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert made.status_code == 200, made.text
    assert "Nato Ora" in logged_client.get("/artisti").text


# ── leggere e modificare ────────────────────────────────────────────────────


def test_the_profile_page_reads_without_fields(logged_client, profile):
    page = logged_client.get(f"/artisti/{profile.id}").text
    read = page.split("data-artist-read", 1)[1].split("</section>", 1)[0]
    assert "<input" not in read
    assert "<textarea" not in read
    assert "Chi Canta" in read
    assert "una nota" in read


def test_the_links_are_clickable(logged_client, profile):
    page = logged_client.get(f"/artisti/{profile.id}").text
    assert 'href="https://open.spotify.com/artist/x"' in page


def test_the_editor_is_there_but_closed(logged_client, profile):
    """Si modifica quando lo si chiede, non sempre."""
    page = logged_client.get(f"/artisti/{profile.id}").text
    assert "data-artist-edit" in page
    editor = page.split("data-artist-editor", 1)[1].split(">", 1)[0]
    assert "hidden" in editor


def test_the_editor_is_filled_with_what_is_there(logged_client, profile):
    page = logged_client.get(f"/artisti/{profile.id}").text
    assert 'value="Chi Canta"' in page
    assert 'value="https://open.spotify.com/artist/x"' in page
    assert f'data-profile-id="{profile.id}"' in page


def test_saving_updates_the_profile(logged_client, db_session, profile):
    saved = logged_client.put(
        f"/api/catalog/artists/{profile.id}",
        json={"name": "Chi Cantava", "links": {}, "notes": ""},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    assert "Chi Cantava" in logged_client.get(f"/artisti/{profile.id}").text


# ── eliminare ───────────────────────────────────────────────────────────────


def test_a_profile_used_by_a_track_is_not_deletable(
    logged_client, db_session, profile
):
    db_session.add(Track(title="Suo", catalog={}, artist_profile_id=profile.id))
    db_session.commit()
    page = logged_client.get(f"/artisti/{profile.id}").text
    command = page.split("data-delete-artist", 1)[1].split(">", 1)[0]
    assert "disabled" in command
    assert "non si elimina" in page


def test_an_unused_profile_is_deletable(logged_client, profile):
    page = logged_client.get(f"/artisti/{profile.id}").text
    command = page.split("data-delete-artist", 1)[1].split(">", 1)[0]
    assert "disabled" not in command


# ── confini ─────────────────────────────────────────────────────────────────


def test_a_missing_profile_is_a_404(logged_client):
    assert logged_client.get("/artisti/999999").status_code == 404


def test_the_pages_need_a_session(logged_client, profile):
    logged_client.cookies.clear()
    for path in ("/artisti", "/artisti/nuovo", f"/artisti/{profile.id}"):
        got = logged_client.get(path, follow_redirects=False)
        assert got.status_code in (302, 303, 307, 401), (path, got.status_code)
        if got.status_code != 401:
            assert "/login" in got.headers.get("location", ""), path


def test_a_name_with_markup_is_shown_as_text(logged_client, db_session):
    row = ArtistProfile(name="<b>Grassetto</b>", name_key="<b>grassetto</b>", links={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/artisti/{row.id}").text
    assert "<b>Grassetto</b>" not in page
    assert "&lt;b&gt;Grassetto&lt;/b&gt;" in page


# ── cache degli script (corretto il 2026-09-21) ─────────────────────────────


def test_unversioned_scripts_must_be_revalidated(logged_client):
    """Senza Cache-Control il browser riusa la copia vecchia senza chiedere:

    dopo un aggiornamento il pulsante resta senza il suo ascoltatore, e dal
    server non si vede niente di sbagliato.
    """
    got = logged_client.get("/static/artists.js")
    assert got.status_code == 200
    assert got.headers.get("cache-control") == "no-cache"


def test_fingerprinted_bundles_may_stay_in_cache(logged_client):
    """Hanno l'impronta nel nome: un contenuto nuovo ha un indirizzo nuovo."""
    from pathlib import Path

    assets = Path("app/static/dist/assets")
    if not assets.is_dir():
        pytest.skip("pacchetto non costruito in questo ambiente")
    built = next((f for f in assets.iterdir() if f.suffix in (".js", ".css")), None)
    if built is None:
        pytest.skip("nessun file costruito")
    got = logged_client.get(f"/static/dist/assets/{built.name}")
    assert "max-age=31536000" in got.headers.get("cache-control", "")
