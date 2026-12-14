"""SIP-0046: crediti, depositi e codici sotto un tab solo."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.models import Track
from tests.conftest import _csrf_from


@pytest.fixture
def track(db_session):
    row = Track(title="Unito", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def _panel(page: str, tab: str) -> str:
    start = page.index(f'<section id="{tab}" class="panel dossier-panel"')
    nxt = re.search(r'<section id="\w+" class="panel dossier-panel"', page[start + 10 :])
    return page[start : start + 10 + nxt.start()] if nxt else page[start:]


# ── il tab ──────────────────────────────────────────────────────────────────


def test_the_tabs_follow_the_order_of_the_work(logged_client, track):
    """Diritti, distribuzione e codici vengono dopo i materiali, in

    quest'ordine: si deposita prima di consegnare, e i codici arrivano dopo
    la consegna (SIP-0046, rivisto il 2026-09-27).
    """
    page = logged_client.get(f"/brani/{track.id}").text
    tabs = re.findall(r'<button type="button" id="tab-(\w+)"', page)
    assert tabs == [
        "dati",
        "foto",
        "copertina",
        "file",
        "materiali",
        "video",
        "diritti",
        "documentazione",
        "release",
        "identificativi",
        "promozione",
        "concludi",
    ], tabs


def test_the_rights_sections_follow_the_work(logged_client, track):
    """Chi ha scritto l'opera, dove e' depositata, con quali prove."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    order = re.findall(r'data-section="(\w+)"', panel)
    assert order == ["crediti", "depositi"]


def test_the_codes_are_a_tab_of_their_own(logged_client, track):
    """La distribuzione sta in mezzo: non possono stare nello stesso tab."""
    page = logged_client.get(f"/brani/{track.id}").text
    assert '<section id="identificativi" class="panel dossier-panel"' in page
    assert "codici-form" in page
    panel = _panel(page, "diritti")
    assert "codici-form" not in panel


def test_only_the_first_section_is_on_the_page(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    assert 'id="crediti" role="tabpanel">' in panel
    for hidden in ("depositi",):
        assert f'id="{hidden}" role="tabpanel" hidden>' in panel, hidden


def test_every_section_has_exactly_one_save(logged_client, track):
    """Niente comandi doppi nella stessa sezione (SIP-0058)."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    for form in ("crediti-form", "deposito-form"):
        assert form in panel, form
    for section in ("crediti", "depositi"):
        body = panel.split(f'id="{section}" role="tabpanel"', 1)[1].split(
            "</section>", 1
        )[0]
        assert body.count('type="submit"') == 1, section


def test_the_index_is_a_tablist_usable_by_a_reader(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    index = panel.split('data-section-index="diritti"', 1)[1].split("</div>", 1)[0]
    assert 'role="tablist"' in panel
    assert index.count('role="tab"') == 2
    assert index.count("aria-controls=") == 2
    assert index.count('aria-selected="true"') == 1


# ── stato ───────────────────────────────────────────────────────────────────


def _status(client, track_id):
    return client.get(f"/api/catalog/tracks/{track_id}").json()["tab_status"]


def test_the_tab_is_as_advanced_as_its_least_advanced_part(logged_client, track):
    status = _status(logged_client, track.id)
    assert status["diritti"]["code"] == "todo"
    assert status["crediti"]["code"] == "todo"
    assert status["depositi"]["code"] == "todo"


def test_credits_alone_do_not_make_the_tab_ready(logged_client, db_session, track):
    track.catalog = {
        "credits": [{"name": "Chi Scrive", "role": "songwriter"}],
        "rights_confirmed": True,
    }
    db_session.commit()
    status = _status(logged_client, track.id)
    assert status["crediti"]["code"] == "ready"
    assert status["diritti"]["code"] == "todo", "manca ancora il deposito"


def test_the_codes_report_missing_post_publication_fields(logged_client, track):
    """Li rilascia il distributore dopo la consegna, non l'autore."""
    assert _status(logged_client, track.id)["identificativi"]["code"] == "todo"


def test_each_section_declares_its_own_state(logged_client, track):
    """Unendo tre tab si perderebbe quale delle parti manca."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    index = panel.split('data-section-index="diritti"', 1)[1].split("</div>", 1)[0]
    assert index.count('<small class="tab-state') == 2  # crediti e depositi


# ── collegamenti ────────────────────────────────────────────────────────────


def test_the_old_anchors_still_name_something(logged_client, track):
    """Il blocco di promozione rimanda ai codici: non si rompe per un riordino."""
    page = logged_client.get(f"/brani/{track.id}").text
    for anchor in ("crediti", "identificativi", "depositi"):
        assert f'id="{anchor}"' in page, anchor
    assert 'data-goto-tab="identificativi"' in page


def test_one_mechanism_drives_every_group_of_sections(logged_client, track):
    """Due copie uguali diventano due comportamenti al primo ritocco."""
    page = logged_client.get(f"/brani/{track.id}").text
    groups = set(re.findall(r'data-section-index="(\w+)"', page))
    assert groups == {"audio", "materiali", "diritti", "documentazione"}
    script = Path("app/static/catalog.js").read_text()
    assert "data-section-index" in script
    assert "sonarpushShowAudioSection" not in script


# ── nomi dall'anagrafica (SIP-0049) ─────────────────────────────────────────


def test_the_producer_field_is_a_chooser(logged_client, track):
    """Lo stesso nome scritto in due modi e' un'opera attribuita a due."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    assert 'data-name-chooser="label"' in panel
    # Non piu' un campo di testo libero fra gli altri.
    assert '<input name="label"' not in panel


def test_the_register_reaches_the_dossier(logged_client, db_session, track):
    from app.models import ArtistProfile

    db_session.add(ArtistProfile(name="Chi Firma", name_key="chi firma"))
    db_session.commit()
    data = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert any(p["name"] == "Chi Firma" for p in data["artist_profiles"])


def test_a_saved_producer_survives_a_reload(logged_client, db_session, track):
    """Il selettore non e' un campo di modulo: il valore va messo a mano."""
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={
            "credits": [{"name": "Chi Scrive", "role": "songwriter"}],
            "rights_confirmed": True,
            "label": "Etichetta Mia",
            "expected_revision": 0,
        },
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    assert 'data-value="Etichetta Mia"' in panel


# ── meno campi (SIP-0051) ───────────────────────────────────────────────────


def test_the_unused_note_fields_are_gone(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    for gone in ("related_rights", "available_versions", "master_location_notes"):
        assert f'name="{gone}"' not in panel, gone


def test_the_data_already_written_is_not_lost(logged_client, db_session, track):
    """Non c'e' piu' dove leggerlo, ma non si butta cio' che l'autore ha scritto."""
    track.catalog = {"related_rights": "una nota di prima"}
    db_session.commit()
    data = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert data["track"]["catalog"]["related_rights"] == "una nota di prima"


def test_the_canvas_reason_moved_to_the_video_tab(logged_client, track):
    """E' cio' che rende completo quel tab senza un Canvas."""
    page = logged_client.get(f"/brani/{track.id}").text
    video = page.split('id="video"', 1)[1].split("</section>", 1)[0]
    assert "canvas_skip_reason" in video
    panel = _panel(page, "diritti")
    assert "canvas_skip_reason" not in panel


def test_the_canvas_reason_still_completes_the_video_tab(
    logged_client, db_session, track
):
    assert (
        logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"][
            "video"
        ]["code"]
        == "todo"
    )
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={
            "credits": [],
            "canvas_skip_reason": "nessun Canvas per questa uscita",
            "expected_revision": 0,
        },
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    db_session.expire_all()
    assert (
        logged_client.get(f"/api/catalog/tracks/{track.id}").json()["tab_status"][
            "video"
        ]["code"]
        == "ready"
    )


def test_saving_the_canvas_reason_keeps_the_credits(logged_client, db_session, track):
    """Il modulo del Canvas mandava tutto il catalogo a un endpoint che ne

    accetta una parte, e ogni salvataggio finiva in un elenco di campi
    rifiutati. Manda solo il proprio campo, e il resto non si tocca.
    """
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={
            "credits": [{"name": "Chi Scrive", "role": "songwriter"}],
            "rights_confirmed": True,
            "publisher": "Editore Mio",
            "expected_revision": 0,
        },
        headers=headers,
    )
    db_session.expire_all()
    revision = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["track"][
        "catalog_revision"
    ]

    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={"canvas_skip_reason": "nessun Canvas", "expected_revision": revision},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    catalog = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["track"][
        "catalog"
    ]
    assert catalog["canvas_skip_reason"] == "nessun Canvas"
    assert catalog["publisher"] == "Editore Mio"
    assert [c["name"] for c in catalog["credits"]] == ["Chi Scrive"]


def test_an_empty_canvas_reason_is_accepted(logged_client, track):
    """Salvare vuoto cancella il motivo: e' legittimo, non un errore."""
    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={"canvas_skip_reason": "", "expected_revision": 0},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert saved.status_code == 200, saved.text


def test_the_canvas_form_sends_only_its_own_field():
    """Il guardiano del difetto: lo script non deve rispedire il catalogo."""
    from pathlib import Path

    script = Path("app/static/catalog.js").read_text()
    block = script.split("#canvas-skip-form", 1)[1].split("});", 1)[0]
    assert "canvas_skip_reason" in block
    assert "...catalog" not in block


# ── i codici come tabella (SIP-0058) ────────────────────────────────────────


def test_every_code_is_visible_at_once(logged_client, track):
    """Erano quattro decisioni per scrivere un ISRC, e due posti per rileggerlo."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "identificativi")
    for kind in ("isrc", "spotify_track", "distributor_track", "store_url"):
        assert f'data-code="{kind}"' in panel, kind
    assert 'id="codici-form" class="catalog-grid" autocomplete="off"' in panel
    assert panel.count("data-code-error hidden") >= 4


def test_code_form_validates_browser_autofill_before_sending():
    script = Path("app/static/catalog.js").read_text()
    assert "validateCodeInput" in script
    assert "Correggi i campi indicati prima di salvare." in script


def test_the_removed_ceremony_is_gone(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    assert 'name="subject"' not in panel
    assert 'name="source"' not in panel
    assert "identifier-import" not in panel
    assert "Import identificativi" not in panel


def test_release_codes_appear_only_with_a_release(logged_client, track):
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    assert 'data-code="upc"' not in panel


def test_the_rights_checkbox_is_last(logged_client, track):
    """E' l'ultima cosa che si fa, non una in mezzo alle altre."""
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "diritti")
    body = panel.split('id="crediti" role="tabpanel"', 1)[1].split("</section>", 1)[0]
    assert body.index("rights_confirmed") > body.index('name="publisher"')
    assert body.index("rights_confirmed") < body.index('type="submit"')


def test_a_valid_isrc_is_saved(logged_client, db_session, track):
    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "ITB252400001"}]},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    codes = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["codes"]
    assert next(r for r in codes["track"] if r["kind"] == "isrc")["value"] == (
        "ITB252400001"
    )


def test_codes_and_public_links_are_saved_together(logged_client, db_session, track):
    spotify_id = "6X7xz6MicsTEjTPXnuAjhe"
    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={
            "codes": [
                {
                    "kind": "spotify_track",
                    "value": f"https://open.spotify.com/track/{spotify_id}",
                }
            ],
            "spotify_url": f"https://open.spotify.com/track/{spotify_id}",
            "smartlink_url": "https://example.com/ascolta",
        },
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    detail = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    spotify_code = next(
        row for row in detail["codes"]["track"] if row["kind"] == "spotify_track"
    )
    assert spotify_code["value"] == f"https://open.spotify.com/track/{spotify_id}"
    saved_track = db_session.get(Track, track.id)
    assert saved_track.spotify_ref_id == spotify_id
    assert saved_track.spotify_ref_type == "track"
    assert saved_track.smartlink_url == "https://example.com/ascolta"

    credits = logged_client.put(
        f"/api/catalog/tracks/{track.id}/crediti",
        json={
            "credits": [{"name": "Chi Scrive", "role": "songwriter"}],
            "rights_confirmed": True,
            "expected_revision": detail["track"]["catalog_revision"],
        },
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert credits.status_code == 200, credits.text
    db_session.expire_all()
    after_credits = logged_client.get(f"/api/catalog/tracks/{track.id}").json()
    assert (
        next(
            row
            for row in after_credits["codes"]["track"]
            if row["kind"] == "spotify_track"
        )["value"]
        == f"https://open.spotify.com/track/{spotify_id}"
    )
    saved_track = db_session.get(Track, track.id)
    assert saved_track.spotify_ref_id == spotify_id
    assert saved_track.smartlink_url == "https://example.com/ascolta"


def test_spotify_album_link_is_refused_for_a_track_code(logged_client, track):
    saved = logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={
            "codes": [
                {
                    "kind": "spotify_track",
                    "value": "https://open.spotify.com/album/6X7xz6MicsTEjTPXnuAjhe",
                }
            ]
        },
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert saved.status_code == 409
    assert "tipo track" in saved.json()["detail"]


def test_a_malformed_isrc_is_refused_with_its_reason(logged_client, track):
    refused = logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "non-un-isrc"}]},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert refused.status_code == 409
    assert "ISRC" in refused.json()["detail"]


def test_an_empty_row_writes_nothing(logged_client, db_session, track):
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "   "}]},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    db_session.expire_all()
    codes = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["codes"]
    assert next(r for r in codes["track"] if r["kind"] == "isrc")["value"] == ""


def test_clearing_a_value_removes_the_code(logged_client, db_session, track):
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "ITB252400001"}]},
        headers=headers,
    )
    logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici",
        json={"codes": [{"kind": "isrc", "value": ""}]},
        headers=headers,
    )
    db_session.expire_all()
    codes = logged_client.get(f"/api/catalog/tracks/{track.id}").json()["codes"]
    assert next(r for r in codes["track"] if r["kind"] == "isrc")["value"] == ""


def test_a_code_already_taken_is_reported(logged_client, db_session):
    from app.models import Track

    first = Track(title="Primo", catalog={})
    second = Track(title="Secondo", catalog={})
    db_session.add_all([first, second])
    db_session.commit()
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    logged_client.put(
        f"/api/catalog/tracks/{first.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "ITB252400002"}]},
        headers=headers,
    )
    clash = logged_client.put(
        f"/api/catalog/tracks/{second.id}/codici",
        json={"codes": [{"kind": "isrc", "value": "ITB252400002"}]},
        headers=headers,
    )
    assert clash.status_code == 409
    assert "altro soggetto" in clash.json()["detail"]


def test_saving_codes_needs_a_session(logged_client, track):
    logged_client.cookies.clear()
    refused = logged_client.put(
        f"/api/catalog/tracks/{track.id}/codici", json={"codes": []}
    )
    assert refused.status_code in (401, 403)


def test_documents_have_their_own_desktop_and_mobile_tab(logged_client, track):
    page = logged_client.get(f"/brani/{track.id}").text
    panel = _panel(page, "documentazione")
    assert 'data-mobile-tab="documentazione"' in page
    assert re.findall(r'data-section="(\w+)"', panel) == ["documenti", "partitura"]
    assert 'data-section-of="documentazione" id="documenti"' in panel
    assert 'data-section-of="documentazione" id="partitura"' in panel
    assert "documento-form" in panel and "partitura-form" in panel
    rights = _panel(page, "diritti")
    assert "documento-form" not in rights and "partitura-form" not in rights


def test_codes_readiness_requires_all_four_and_selected_release(
    logged_client, db_session, track
):
    from app.models import CatalogIdentifier, Release, ReleaseTrack

    single = Release(title="Singolo", kind="single", data={})
    album = Release(title="Album", kind="album", data={})
    db_session.add_all([single, album])
    db_session.flush()
    db_session.add_all(
        [
            ReleaseTrack(release_id=row.id, track_id=track.id, position=1)
            for row in (single, album)
        ]
    )
    db_session.add_all(
        [
            CatalogIdentifier(
                track_id=track.id,
                kind="isrc",
                value="ITABC2600042",
                source="manual",
                status="accepted",
            ),
            CatalogIdentifier(
                track_id=track.id,
                kind="spotify_track",
                value="6X7xz6MicsTEjTPXnuAjhe",
                source="manual",
                status="accepted",
            ),
            CatalogIdentifier(
                release_id=album.id,
                kind="upc",
                value="882100748569",
                source="manual",
                status="accepted",
            ),
        ]
    )
    track.catalog = {"distributor": "Distributore"}
    db_session.commit()
    assert _status(logged_client, track.id)["identificativi"]["code"] == "todo"
    page = logged_client.get(f"/brani/{track.id}#concludi").text
    assert "Mancano in Codici e link: UPC/EAN." in page
    assert (
        "Mancano in Codici e link"
        not in logged_client.get(f"/brani/{track.id}?release_id={album.id}").text
    )
    db_session.add(
        CatalogIdentifier(
            release_id=single.id,
            kind="upc",
            value="882100748570",
            source="manual",
            status="accepted",
        )
    )
    db_session.commit()
    assert _status(logged_client, track.id)["identificativi"]["code"] == "ready"
    track.catalog = {}
    db_session.commit()
    assert _status(logged_client, track.id)["identificativi"]["code"] == "todo"


def test_conclusion_panel_and_promotion_status(logged_client, db_session, track):
    from app.models import Campaign, ContentDraft, GenerationJob

    assert _status(logged_client, track.id)["promozione"]["code"] == "todo"
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "concludi")
    assert "Concludi comunque" in panel
    assert 'data-goto-tab="identificativi"' in panel
    assert f'data-conclude="{track.id}"' in panel
    campaign = Campaign(track_id=track.id, name="Promo")
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        ContentDraft(
            campaign_id=campaign.id, caption="Testo pronto", generated_by="manual"
        )
    )
    job = GenerationJob(
        campaign_id=campaign.id,
        kind="stems",
        key="conclusion-progress",
        state="queued",
        payload={},
    )
    db_session.add(job)
    db_session.commit()
    assert _status(logged_client, track.id)["promozione"]["code"] == "ready"
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "concludi")
    assert 'class="disabled" disabled' in panel
    assert "data-conclude=" not in panel
    job.state = "succeeded"
    from datetime import UTC, datetime

    track.closed_at = datetime.now(UTC)
    db_session.commit()
    panel = _panel(logged_client.get(f"/brani/{track.id}").text, "concludi")
    assert f'data-reopen="{track.id}"' in panel
    assert "data-conclude=" not in panel
