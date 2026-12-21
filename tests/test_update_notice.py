"""SIP-0062: l'avviso di versione nuova e l'invito a installare."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.api import pwa


@pytest.fixture(autouse=True)
def fresh_build_id():
    pwa.build_id.cache_clear()
    yield
    pwa.build_id.cache_clear()


# ── il worker aspetta ───────────────────────────────────────────────────────


def test_the_worker_does_not_take_over_by_itself():
    """Il momento dell'aggiornamento lo sceglie l'autore, non il browser."""
    source = Path("app/static/sw.js").read_text()
    install = source.split("addEventListener('install'", 1)[1].split("});", 1)[0]
    assert "skipWaiting" not in install


def test_the_worker_listens_for_the_release_message():
    source = Path("app/static/sw.js").read_text()
    assert "action === 'skipWaiting'" in source


def test_a_different_message_does_nothing():
    source = Path("app/static/sw.js").read_text()
    handler = source.split("addEventListener('message'", 1)[1].split("});", 1)[0]
    # Una sola azione riconosciuta, dentro una condizione.
    assert handler.count("skipWaiting()") == 1
    assert "if (" in handler


# ── la versione cambia da sola ──────────────────────────────────────────────


def test_the_served_worker_carries_a_build_id(logged_client):
    body = logged_client.get("/sw.js").text
    assert pwa.BUILD_MARKER not in body
    assert f"const VERSION = '{pwa.build_id()}'" in body


def test_the_build_id_changes_when_the_code_changes(tmp_path, monkeypatch):
    """Una costante scritta a mano resterebbe identica fra due rilasci, e il

    browser non avrebbe nessun aggiornamento da annunciare.
    """
    fake = tmp_path / "static"
    (fake / "dist" / ".vite").mkdir(parents=True)
    (fake / "dist" / ".vite" / "manifest.json").write_text('{"main":"a"}')
    for name in ("sw.js", "pwa.js", "catalog.js", "app.css"):
        (fake / name).write_text("prima")
    monkeypatch.setattr(pwa, "STATIC", fake)

    pwa.build_id.cache_clear()
    before = pwa.build_id()
    (fake / "catalog.js").write_text("dopo")
    pwa.build_id.cache_clear()
    assert pwa.build_id() != before


def test_the_build_id_is_stable_without_changes(tmp_path, monkeypatch):
    fake = tmp_path / "static"
    fake.mkdir()
    (fake / "sw.js").write_text("x")
    monkeypatch.setattr(pwa, "STATIC", fake)
    pwa.build_id.cache_clear()
    first = pwa.build_id()
    pwa.build_id.cache_clear()
    assert pwa.build_id() == first


# ── quando l'avviso non deve comparire ──────────────────────────────────────


def test_the_notice_waits_for_what_the_author_touched():
    """Confrontare un campo con il suo valore predefinito diceva sempre di si':

    un `<select>` reso senza `selected` esplicito risulta sempre diverso.
    """
    source = Path("app/static/pwa.js").read_text()
    assert "defaultValue" not in source
    assert "defaultSelected" not in source
    assert "addEventListener('input'" in source
    assert "addEventListener('change'" in source


def test_a_running_job_holds_the_notice_back():
    source = Path("app/static/pwa.js").read_text()
    assert "data-job-timer" in source
    assert "running" in source


# ── la pagina ───────────────────────────────────────────────────────────────


@pytest.fixture
def page(logged_client):
    return logged_client.get("/").text


def test_the_page_carries_the_notice_hidden(page):
    assert 'id="pwa-update"' in page
    strip = page.split('id="pwa-update"', 1)[1].split(">", 1)[0]
    assert "hidden" in strip
    assert "data-pwa-apply" in page and "data-pwa-later" in page


def test_the_install_entry_starts_hidden(page):
    assert 'id="pwa-install"' in page
    entry = page.split('id="pwa-install"', 1)[1].split(">", 1)[0]
    assert "hidden" in entry


def test_safari_gets_instructions_instead_of_a_prompt(page):
    """Non espone l'evento: dire come si fa e' l'unica cosa possibile."""
    assert 'id="pwa-install-help"' in page
    assert "Aggiungi alla schermata Home" in page
    assert "Modifica azioni" in page
    assert "Apri come app web" in page


def test_the_script_is_loaded_once(page):
    assert page.count('src="/static/pwa.js"') == 1
