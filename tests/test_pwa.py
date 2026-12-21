"""SIP-0060: installabile da telefono."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "non è un PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


# ── il manifesto ────────────────────────────────────────────────────────────


def test_the_manifest_answers(logged_client):
    got = logged_client.get("/manifest.webmanifest")
    assert got.status_code == 200
    assert "manifest" in got.headers["content-type"]


def test_the_manifest_declares_what_an_install_needs(logged_client):
    data = logged_client.get("/manifest.webmanifest").json()
    assert data["name"]
    assert data["start_url"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"] and data["background_color"]


def test_it_is_standalone_not_fullscreen(logged_client):
    """Togliere la barra di sistema toglie l'ora e la batteria a chi lavora."""
    assert logged_client.get("/manifest.webmanifest").json()["display"] == "standalone"


def test_the_manifest_is_valid_json_on_disk():
    json.loads(Path("app/static/manifest.webmanifest").read_text())


# ── le icone ────────────────────────────────────────────────────────────────


def test_every_declared_icon_exists_and_measures_what_it_says(logged_client):
    for icon in logged_client.get("/manifest.webmanifest").json()["icons"]:
        got = logged_client.get(icon["src"])
        assert got.status_code == 200, icon["src"]
        declared = tuple(int(n) for n in icon["sizes"].split("x"))
        assert _png_size(got.content) == declared, icon["src"]


def test_there_is_a_maskable_icon(logged_client):
    """Android ritaglia in tondo: senza, il marchio perde gli angoli."""
    icons = logged_client.get("/manifest.webmanifest").json()["icons"]
    assert any(i.get("purpose") == "maskable" for i in icons)


def test_the_browser_tab_has_its_icon(logged_client):
    got = logged_client.get("/favicon.ico")
    assert got.status_code == 200
    assert len(got.content) > 200


# ── il documento ────────────────────────────────────────────────────────────


@pytest.fixture
def page(logged_client):
    return logged_client.get("/").text


def test_the_document_declares_the_manifest_and_the_icon(page):
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert 'rel="icon"' in page
    assert 'name="theme-color"' in page


def test_the_document_registers_the_service_worker(page):
    """La registrazione vive nello script che gestisce anche l'avviso

    di versione nuova (SIP-0062), non piu' in linea nel documento.
    """
    from pathlib import Path

    assert 'src="/static/pwa.js"' in page
    script = Path("app/static/pwa.js").read_text()
    assert "serviceWorker" in script
    assert "'/sw.js'" in script


# ── il service worker ───────────────────────────────────────────────────────


def test_the_service_worker_is_served_from_the_root(logged_client):
    """Da /static/ controllerebbe solo quella cartella."""
    got = logged_client.get("/sw.js")
    assert got.status_code == 200
    assert got.headers.get("service-worker-allowed") == "/"
    assert "javascript" in got.headers["content-type"]


def test_it_never_caches_pages_or_api_calls():
    """Un browser che serve una pagina vecchia e' il difetto che abbiamo

    gia' incontrato: si conservano solo i file con l'impronta nel nome.
    """
    source = Path("app/static/sw.js").read_text()
    allowed = source.split("function cacheable", 1)[1].split("}", 1)[0]
    assert "/static/dist/assets/" in allowed
    assert "/api/" not in allowed
    # Nessun percorso di pagina fra quelli conservati.
    assert "'/'" not in allowed


def test_it_drops_the_caches_of_older_versions():
    source = Path("app/static/sw.js").read_text()
    assert "caches.delete" in source
    assert "skipWaiting" in source and "clients.claim" in source


def test_it_answers_a_page_when_the_network_is_missing():
    source = Path("app/static/sw.js").read_text()
    assert "navigate" in source
    assert "Serve la connessione" in source


# ── la navigazione su telefono ──────────────────────────────────────────────


def test_the_section_choice_comes_before_the_hero(logged_client, db_session):
    """Stava sotto copertina, riproduttore e prossima azione."""
    from app.models import Track

    row = Track(title="Su telefono", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    assert page.index("dossier-mobile-nav") < page.index('class="track-hero"')


def test_the_icon_navigation_is_pinned_on_narrow_screens():
    css = Path("frontend/styles/app.css").read_text()
    rule = css.split(".dossier-mobile-nav {", 1)[1].split("}", 1)[0]
    assert "sticky" in rule


def test_mobile_navigation_uses_icon_buttons_not_a_dropdown(logged_client, db_session):
    from app.models import Track

    row = Track(title="Navigazione mobile", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    mobile = page.split('class="dossier-mobile-nav"', 1)[1].split("</nav>", 1)[0]
    assert "<select" not in mobile
    import re

    desktop_ids = re.findall(r'data-tab="([^" ]+)"', page)
    mobile_ids = re.findall(r'data-mobile-tab="([^" ]+)"', mobile)
    assert "Immagini e copertina" in page and "Pubblicazione" in page
    assert 'data-goto-tab="copertina"' in page
    assert 'id="copertina"' in page.split('<section id="foto"', 1)[1]
    assert 'Creare una release' not in page.split('class="track-phase"', 1)[1].split(
        '</div>', 1
    )[0]
    assert "<h1>Navigazione mobile</h1>" in page
    assert "Dati del brano" in page and "Autori e diritti" in page
    assert "app-topbar" not in page
    assert mobile_ids == desktop_ids
    assert mobile.count("<svg") == len(mobile_ids)
    assert (
        mobile_ids.index("diritti")
        < mobile_ids.index("documentazione")
        < mobile_ids.index("release")
    )
    assert 'data-mobile-tab="foto"' in mobile
    assert desktop_ids == [
        "dati", "diritti", "documentazione", "file", "foto",
        "video", "materiali", "release", "identificativi", "promozione", "concludi",
    ]
    menu = page.split('<dialog id="section-list"', 1)[1].split("</dialog>", 1)[0]
    assert re.findall(r'data-goto-tab="([^"]+)"', menu) == desktop_ids
    assert page.count('aria-controls="section-list"') == 2
    for source, target in [
        ("foto", "video"), ("video", "materiali"),
        ("materiali", "release"),
    ]:
        start = f'<section id="{source}" class="panel dossier-panel"'
        panel = page.split(start, 1)[1].split('class="panel dossier-panel"', 1)[0]
        assert f'data-goto-tab="{target}"' in panel
