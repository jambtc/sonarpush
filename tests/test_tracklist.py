"""SIP-0023: homepage list, work status distinct from distribution status."""

from __future__ import annotations

import io
import subprocess
import wave
from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import (
    Campaign,
    CatalogIdentifier,
    ContentDraft,
    GenerationJob,
    Release,
    ReleaseTrack,
    Track,
    TrackMedia,
)
from app.services import distribution as d
from app.services import generation as g
from app.services import track_archive as archive
from tests.conftest import _csrf_from


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


@pytest.fixture
def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x00\x00" * 44100 * 4)
    return out.getvalue()


def make_track(session, title, artist="Interprete", **extra):
    track = Track(title=title, catalog=d.Catalog(artist=artist, **extra).model_dump())
    session.add(track)
    session.commit()
    session.refresh(track)
    return track


def link_release(session, track, *, state="draft", data=None):
    release = Release(title=f"Release {track.title}", data=data or {}, state=state)
    session.add(release)
    session.flush()
    session.add(ReleaseTrack(release_id=release.id, track_id=track.id, position=1))
    session.commit()
    return release


def headers(client):
    return {"X-CSRF-Token": _csrf_from(client.get("/").text)}


def test_homepage_shows_archived_cover_not_only_legacy_artwork_path(
    logged_client, db_session, user, archive_env
):
    """Segnalato dall'autore: pubblicate due release, la copertina spariva

    dall'homepage. Causa: mostrava solo Track.artwork_path, non una
    copertina caricata (o rimasta solo) nell'archivio persistente.
    """
    track = make_track(db_session, "Con copertina archiviata")
    link_release(db_session, track, state="published")
    path = archive_env / "cover.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=1000x1000",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    archive.store(
        db_session, track.id, user.id, "cover", io.BytesIO(path.read_bytes()), "c.jpg"
    )
    db_session.commit()

    page = logged_client.get("/").text
    start = page.index(f'data-track-row="{track.id}"')
    row = page[start : start + 800]
    assert f"/api/tracks/{track.id}/artwork" in row
    assert "thumbnail=1" in row
    assert "cover-empty" not in row


def _row(page: str, track_id: int) -> str:
    start = page.rindex("<li", 0, page.index(f'data-track-row="{track_id}"'))
    return page[start : page.index("</li>", start)]


def test_homepage_lists_tracks_as_rows_with_accessible_navigation(
    logged_client, db_session
):
    """SIP-0084: one row layout, no grid/list switch."""
    make_track(db_session, "Vista densa")

    page = logged_client.get("/").text

    assert "data-track-rows" in page
    assert "data-catalog-layout" not in page
    assert "track-card" not in page
    assert "data-list-search" in page
    assert "data-list-player" in page
    assert 'aria-current="page"' in page
    assert 'id="confirm-dialog"' in page


def test_artist_before_release(logged_client, db_session):
    track = make_track(db_session, "No artist", artist="")
    row = _row(logged_client.get("/").text, track.id)
    assert f'href="/brani/{track.id}#dati">Indicare l’artista</a>' in row
    track.catalog = {**track.catalog, "artist": "Artist"}
    db_session.commit()
    row = _row(logged_client.get("/").text, track.id)
    assert f'href="/brani/{track.id}#release">Creare una release</a>' in row


def test_open_row_links_the_track_and_its_next_action(logged_client, db_session):
    track = make_track(db_session, "Riga aperta")
    link_release(db_session, track)

    row = _row(logged_client.get("/").text, track.id)

    assert f'href="/brani/{track.id}" data-row-link' in row
    assert f'class="row-next" href="/brani/{track.id}#release"' in row
    assert f'href="/brani/{track.id}#concludi">Concludi</a>' in row
    assert f'data-playlist-menu="{track.id}"' in row
    assert "data-reopen" not in row and "data-delete-track" not in row


def test_closed_row_offers_reopen_and_delete(logged_client, db_session):
    track = make_track(db_session, "Riga conclusa")
    track.closed_at = g.now()
    db_session.commit()

    row = _row(logged_client.get("/?vista=conclusi").text, track.id)

    assert "is-closed" in row
    assert f'data-reopen="{track.id}"' in row
    assert f'data-delete-track="{track.id}"' in row
    assert 'class="row-next is-done"' in row
    assert "#concludi" not in row


def test_row_listen_needs_an_available_master(
    logged_client, db_session, user, archive_env, wav_bytes
):
    silent = make_track(db_session, "Senza master")
    loud = make_track(db_session, "Con master")
    master = archive.store(
        db_session, loud.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()

    page = logged_client.get("/").text

    without = _row(page, silent.id)
    assert "data-row-play" not in without
    assert 'class="row-play" disabled' in without
    assert "ancora nessun master da ascoltare" in without

    playable = _row(page, loud.id)
    assert f'data-play-url="/api/catalog/media/{master.id}/preview"' in playable
    assert 'aria-label="Ascolta: Con master"' in playable
    assert 'data-label-pause="Pausa: Con master"' in playable
    assert '<span class="row-duration">0:04</span>' in playable


def test_row_escapes_titles_in_text_and_attributes(
    logged_client, db_session, user, archive_env, wav_bytes
):
    hostile = '<img src=x onerror="alert(1)">'
    track = make_track(db_session, hostile, artist='"><script>x</script>')
    archive.store(db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav")
    db_session.commit()

    row = _row(logged_client.get("/").text, track.id)

    assert hostile not in row
    assert "<script>x</script>" not in row
    assert "&lt;img src=x onerror=" in row
    assert "onerror=&#34;alert(1)&#34;" in row or "onerror=&quot;alert(1)&quot;" in row


def test_summary_line_keeps_the_filter_links(logged_client, db_session):
    make_track(db_session, "Riepilogo")

    page = logged_client.get("/").text

    assert 'href="/?vista=aperti">1 aperto</a>' in page
    assert (
        'href="/?vista=aperti&amp;stato=ready">'
        "0 brani con pacchetto pronto per la consegna</a>"
        in page
    )
    assert "<h1>Brani</h1>" in page
    assert "Studio musicale" not in page and "I tuoi brani" not in page
    assert page.index('id="homepage"') < page.index('id="new-track"')
    assert "Lavorazioni in corso" not in page


def test_published_header_leaves_missing_codes_to_tab_status(logged_client, db_session):
    track = make_track(db_session, "Published")
    link_release(db_session, track, state="published")
    page = logged_client.get(f"/brani/{track.id}").text
    header = page.split('class="track-phase"', 1)[1].split("</div>", 1)[0]
    assert "Pubblicato" in header
    assert "Verificare Canvas e identificativi" not in header
    assert "#identificativi" not in header
    tab = page.split('id="tab-identificativi"', 1)[1].split("</button>", 1)[0]
    assert "tab-state-todo" in tab


def test_default_view_open_excludes_closed_shows_published(logged_client, db_session):
    open_track = make_track(db_session, "Aperto")
    closed_track = make_track(db_session, "Concluso")
    closed_track.closed_at = g.now()
    db_session.commit()
    link_release(db_session, open_track, state="published")

    default_view = logged_client.get("/")
    assert "Aperto" in default_view.text
    assert "Pubblicato" in default_view.text
    assert "Concluso" not in default_view.text

    everything = logged_client.get("/?vista=tutti")
    assert "Aperto" in everything.text and "Concluso" in everything.text

    only_closed = logged_client.get("/?vista=conclusi")
    assert "Concluso" in only_closed.text and "Aperto" not in only_closed.text


def test_default_sort_is_release_date_desc_with_no_date_first(logged_client, db_session):
    """L'autore ha chiesto: ordine per data di pubblicazione decrescente,

    senza data in cima — non l'ultimo aggiornamento come prima.
    """
    # Titoli distintivi: "Nuovo brano" e' gia' un link fisso in cima alla
    # pagina, un titolo generico farebbe combaciare quello per sbaglio.
    no_date = make_track(db_session, "TrackSenzaData")
    link_release(db_session, no_date, data={})
    older = make_track(db_session, "TrackVecchio")
    link_release(db_session, older, data={"actual_date": "2026-01-01"})
    newer = make_track(db_session, "TrackRecente")
    link_release(db_session, newer, data={"actual_date": "2026-06-01"})
    planned_only = make_track(db_session, "TrackPrevisto")
    link_release(db_session, planned_only, data={"planned_date": "2026-03-01"})

    page = logged_client.get("/")
    assert 'value="release_date" selected' in page.text
    positions = {
        title: page.text.index(title)
        for title in ("TrackSenzaData", "TrackRecente", "TrackPrevisto", "TrackVecchio")
    }
    assert positions["TrackSenzaData"] < positions["TrackRecente"]
    assert positions["TrackRecente"] < positions["TrackPrevisto"]
    assert positions["TrackPrevisto"] < positions["TrackVecchio"]


def test_empty_catalog_vs_empty_filter_message(logged_client, db_session):
    empty = logged_client.get("/")
    assert "Nessun brano ancora" in empty.text

    make_track(db_session, "Unico")
    no_match = logged_client.get("/?q=inesistente")
    assert "Nessun risultato per questi filtri" in no_match.text


def test_homepage_summary_counts_open_ready_and_active_jobs(logged_client, db_session):
    ready = make_track(db_session, "Pronto")
    link_release(db_session, ready, state="ready")
    closed = make_track(db_session, "Chiuso")
    closed.closed_at = g.now()
    campaign = Campaign(track_id=ready.id, name="attiva")
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        GenerationJob(
            campaign_id=campaign.id,
            kind="canvas",
            key="summary-active",
            payload={},
            state="running",
        )
    )
    db_session.commit()

    page = logged_client.get("/")
    assert ">1 aperto</a>" in page.text
    assert ">1 brano con pacchetto pronto per la consegna</a>" in page.text
    # Un solo job attivo: il conteggio sommava anche i PublishJob, rimossi con
    # la chiusura di SIP-0009.
    assert "<span>Lavorazioni in corso: 1</span>" in page.text


def test_ready_package_is_not_described_as_still_to_prepare(logged_client, db_session):
    track = make_track(db_session, "Pacchetto approvato")
    link_release(db_session, track, state="ready")

    page = logged_client.get("/").text
    row = _row(page, track.id)
    assert "Pacchetto pronto per la consegna" in row
    assert "Preparare il pacchetto" not in row


def test_multiple_releases_show_latest_real_state(logged_client, db_session):
    track = make_track(db_session, "Singolo poi album")
    link_release(db_session, track, state="draft")
    link_release(db_session, track, state="ready")

    page = logged_client.get("/").text
    row = _row(page, track.id)
    assert "Pacchetto pronto per la consegna" in row
    assert "Vedi dettaglio release" not in row


def test_published_release_with_codes_points_to_promotion_until_material_exists(
    logged_client, db_session
):
    track = make_track(db_session, "Pubblicato con codici")
    release = link_release(db_session, track, state="published")
    track.catalog = {**track.catalog, "distributor": "Distributore"}
    db_session.add_all(
        [
            CatalogIdentifier(
                track_id=track.id,
                kind="spotify_track",
                value="https://open.spotify.com/track/6X7xz6MicsTEjTPXnuAjhe",
                source="manual",
                status="accepted",
            ),
            CatalogIdentifier(
                release_id=release.id,
                kind="upc",
                value="882100748569",
                source="manual",
                status="accepted",
            ),
        ]
    )
    db_session.add(
        CatalogIdentifier(
            track_id=track.id,
            kind="isrc",
            value="ITABC2600042",
            source="distributore",
            status="accepted",
        )
    )
    db_session.commit()

    page = logged_client.get("/").text
    row = _row(page, track.id)
    assert "Preparare promozione" in row
    assert f'href="/brani/{track.id}#promozione"' in row

    campaign = Campaign(track_id=track.id, name="Promozione")
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        ContentDraft(
            campaign_id=campaign.id,
            caption="Testo pronto",
            generated_by="manual",
        )
    )
    db_session.commit()

    page = logged_client.get("/").text
    row = _row(page, track.id)
    assert "Lavorazione pronta da concludere" in row
    assert f'href="/brani/{track.id}#concludi"' in row


def test_promotional_video_alone_marks_promotion_ready(
    logged_client, db_session, user, archive_env
):
    track = make_track(db_session, "Promo video")
    release = link_release(db_session, track, state="published")
    track.catalog = {**track.catalog, "distributor": "Distributore"}
    db_session.add_all(
        [
            CatalogIdentifier(
                track_id=track.id,
                kind="spotify_track",
                value="https://open.spotify.com/track/6X7xz6MicsTEjTPXnuAjhe",
                source="manual",
                status="accepted",
            ),
            CatalogIdentifier(
                release_id=release.id,
                kind="upc",
                value="882100748569",
                source="manual",
                status="accepted",
            ),
        ]
    )
    db_session.add(
        CatalogIdentifier(
            track_id=track.id,
            kind="isrc",
            value="ITABC2600043",
            source="distributore",
            status="accepted",
        )
    )
    path = archive_env / "archive" / "promo.mp4"
    path.parent.mkdir()
    path.write_bytes(b"video")
    db_session.add(
        TrackMedia(
            track_id=track.id,
            role="video",
            version=1,
            original_filename="promo.mp4",
            content_type="video/mp4",
            size_bytes=5,
            sha256="a" * 64,
            technical={"promo_video": {"duration": 6}},
            storage_path=str(path),
            uploader_id=user.id,
        )
    )
    db_session.commit()

    page = logged_client.get("/").text
    row = _row(page, track.id)
    assert "Lavorazione pronta da concludere" in row
    assert f'href="/brani/{track.id}#concludi"' in row


def test_conclude_requires_csrf_current_version_and_records_audit(
    logged_client, db_session, user
):
    track = make_track(db_session, "Da concludere")

    no_csrf = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={"reason": "", "expected_updated_at": track.updated_at.isoformat()},
    )
    assert no_csrf.status_code == 400

    stale = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={
            "reason": "",
            "expected_updated_at": (track.updated_at - timedelta(days=1)).isoformat(),
        },
        headers=headers(logged_client),
    )
    assert stale.status_code == 409
    assert "cambiato" in stale.json()["detail"]

    ok = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={"reason": "fatto", "expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert ok.status_code == 200
    db_session.refresh(track)
    assert track.closed_at is not None
    assert track.close_reason == "fatto"
    assert track.closed_by == user.id


def test_conclude_blocked_by_active_generation_job(logged_client, db_session):
    track = make_track(db_session, "Con job attivo")
    campaign = Campaign(track_id=track.id, name="c")
    db_session.add(campaign)
    db_session.flush()
    db_session.add(
        GenerationJob(
            campaign_id=campaign.id, kind="canvas", key="k-1", payload={}, state="running"
        )
    )
    db_session.commit()

    resp = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={"reason": "", "expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert resp.status_code == 409
    assert "attive" in resp.json()["detail"]


def test_conclude_and_reopen_preserve_media_and_identifiers(
    logged_client, db_session, user, archive_env, wav_bytes
):
    track = make_track(db_session, "Con archivio")
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    identifier = d.propose_id(
        db_session, track.id, None, "isrc", "USRC17607839", "manuale"
    )
    db_session.commit()
    db_session.refresh(track)

    conclude = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={"reason": "", "expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert conclude.status_code == 200
    assert archive.available(master)
    assert db_session.get(CatalogIdentifier, identifier.id) is not None

    db_session.refresh(track)
    reopen = logged_client.post(
        f"/api/tracks/{track.id}/reopen",
        json={"expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert reopen.status_code == 200
    db_session.refresh(track)
    assert track.closed_at is None
    assert archive.available(master)


def test_delete_requires_conclusion_and_removes_track_files_and_release(
    logged_client, db_session, user, archive_env, wav_bytes
):
    track = make_track(db_session, "Da eliminare")
    release = link_release(db_session, track, state="published")
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "master.wav"
    )
    db_session.commit()
    path = archive.media_path(media)

    open_response = logged_client.request(
        "DELETE",
        f"/api/tracks/{track.id}",
        json={"expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert open_response.status_code == 409
    assert path.exists()

    concluded = logged_client.post(
        f"/api/tracks/{track.id}/conclude",
        json={"reason": "finito", "expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert concluded.status_code == 200
    db_session.refresh(track)
    page = logged_client.get("/?vista=conclusi").text
    row = _row(page, track.id)
    assert "Riapri" in row and "Elimina" in row
    assert "Prossima azione" not in row
    assert "Lavorazione conclusa" not in row
    detail = logged_client.get(f"/brani/{track.id}").text
    hero = detail.split('<section class="track-hero">', 1)[1].split("</section>", 1)[0]
    assert "Prossima azione" not in hero
    assert "Lavorazione conclusa" not in hero

    removed = logged_client.request(
        "DELETE",
        f"/api/tracks/{track.id}",
        json={"expected_updated_at": track.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert removed.status_code == 200
    assert removed.json()["files"] == 1
    assert not path.exists()
    assert db_session.get(Track, track.id) is None
    assert db_session.get(Release, release.id) is None


def test_delete_blocks_track_in_shared_release(logged_client, db_session):
    first = make_track(db_session, "Uno")
    second = make_track(db_session, "Due")
    release = link_release(db_session, first, state="published")
    db_session.add(ReleaseTrack(release_id=release.id, track_id=second.id, position=2))
    first.closed_at = g.now()
    db_session.commit()

    response = logged_client.request(
        "DELETE",
        f"/api/tracks/{first.id}",
        json={"expected_updated_at": first.updated_at.isoformat()},
        headers=headers(logged_client),
    )
    assert response.status_code == 409
    assert "altre tracce" in response.json()["detail"]
    assert db_session.get(Track, first.id) is not None


def test_pagination_and_hostile_params_do_not_crash(logged_client, db_session):
    for i in range(11):
        make_track(db_session, f"Brano {i:02d}")

    page1 = logged_client.get("/?per_pagina=10&pagina=1")
    assert "Pagina 1 di 2" in page1.text

    page2 = logged_client.get("/?per_pagina=10&pagina=2")
    assert "Pagina 2 di 2" in page2.text

    beyond = logged_client.get("/?per_pagina=10&pagina=999")
    assert beyond.status_code == 200
    assert "Pagina 2 di 2" in beyond.text

    hostile = logged_client.get(
        "/?per_pagina=7&ordina=nope&direzione=sideways&stato=inventato&pagina=-3&q="
        + "x" * 5000
    )
    assert hostile.status_code == 200


def test_search_by_title_artist_and_identifier(logged_client, db_session):
    alpha = make_track(db_session, "Canzone Alpha", artist="Artista Uno")
    make_track(db_session, "Canzone Beta", artist="Artista Due")
    d.propose_id(db_session, alpha.id, None, "isrc", "USRC17607839", "manuale")
    db_session.commit()

    by_title = logged_client.get("/?q=Alpha")
    assert "Canzone Alpha" in by_title.text and "Canzone Beta" not in by_title.text

    by_artist = logged_client.get("/?q=Artista+Due")
    assert "Canzone Beta" in by_artist.text and "Canzone Alpha" not in by_artist.text

    by_code = logged_client.get("/?q=USRC17607839")
    assert "Canzone Alpha" in by_code.text


def test_status_filter_matches_release_state(logged_client, db_session):
    track = make_track(db_session, "In consegna")
    link_release(db_session, track, state="ready")
    link_release(db_session, track, state="ready")
    link_release(db_session, make_track(db_session, "Secondo"), state="ready")
    make_track(db_session, "Senza pacchetto")

    matches = logged_client.get("/?stato=ready")
    assert "In consegna" in matches.text
    assert "Secondo" in matches.text and "Senza pacchetto" not in matches.text
    assert ">2 brani con pacchetto pronto per la consegna</a>" in matches.text
    assert (
        'value="ready" selected>Pacchetto pronto per la consegna</option>'
        in matches.text
    )

    no_match = logged_client.get("/?stato=published")
    assert "In consegna" not in no_match.text


def test_a_bookmark_to_the_removed_flow_lands_on_the_track(logged_client, db_session):
    """Il collegamento conteneva il brano: buttarlo sarebbe scortese."""
    track = make_track(db_session, "Storico")

    with_track = logged_client.get(
        f"/?track={track.id}&passo=content", follow_redirects=False
    )
    assert with_track.status_code == 307
    assert with_track.headers["location"] == f"/brani/{track.id}"


def test_a_bookmark_without_a_track_lands_on_the_list(logged_client, db_session):
    make_track(db_session, "Qualsiasi")
    landed = logged_client.get("/?nuova=1", follow_redirects=False)
    assert landed.status_code == 200


def test_the_guided_flow_is_gone(logged_client, db_session):
    """SIP-0045: la pagina esce dal prodotto, non resta come doppione."""
    track = make_track(db_session, "Attivo")
    assert logged_client.get("/lavorazione", follow_redirects=False).status_code == 404
    page = logged_client.get(f"/brani/{track.id}").text
    assert "/lavorazione" not in page


def test_no_page_links_to_the_removed_flow(logged_client, db_session):
    make_track(db_session, "Qualsiasi")
    for path in ("/", "/raccolte"):
        assert "/lavorazione" not in logged_client.get(path).text, path


def test_new_track_button_no_longer_links_old_wizard(logged_client, db_session):
    """'Nuovo brano' andava dritto nel vecchio percorso: l'autore ha chiesto

    di rivederlo, l'ingresso ora e' la scheda a tab.
    """
    page = logged_client.get("/")
    assert 'href="/lavorazione?track=0"' not in page.text
    assert 'id="new-track"' in page.text

    created = logged_client.post(
        "/api/tracks",
        json={"title": "Creato da homepage"},
        headers=headers(logged_client),
    )
    assert created.status_code == 200
    track_id = created.json()["id"]
    assert logged_client.get(f"/brani/{track_id}").status_code == 200


def test_homepage_search_requires_auth(client):
    resp = client.get("/?q=demo", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


# ── aggiungere a una playlist (SIP-0052) ────────────────────────────────────


def test_a_track_is_added_to_the_end_without_touching_the_rest(logged_client, db_session):
    from app.models import TrackCollection
    from app.services import track_collections
    from tests.conftest import _csrf_from

    first = make_track(db_session, "Primo")
    second = make_track(db_session, "Secondo")
    collection = TrackCollection(title="Mia", description="", revision=1)
    db_session.add(collection)
    db_session.flush()
    track_collections.add_track(db_session, collection, first, 1)
    db_session.commit()
    before = collection.revision

    added = logged_client.post(
        f"/api/catalog/collections/{collection.id}/tracks",
        json={"track_id": second.id},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert added.status_code == 200, added.text
    assert added.json()["added"] is True
    db_session.expire_all()
    rows = track_collections.items(db_session, collection.id)
    assert [row.track_id for row in rows] == [first.id, second.id]
    assert collection.title == "Mia"
    assert collection.revision > before


def test_the_same_track_is_not_added_twice(logged_client, db_session):
    from app.models import TrackCollection
    from app.services import track_collections

    track = make_track(db_session, "Unico")
    collection = TrackCollection(title="Mia", description="", revision=1)
    db_session.add(collection)
    db_session.flush()
    assert track_collections.add_track(db_session, collection, track, 1) is True
    assert track_collections.add_track(db_session, collection, track, 1) is False
    db_session.commit()
    assert len(track_collections.items(db_session, collection.id)) == 1


def test_a_track_can_be_removed_and_order_is_compacted(logged_client, db_session):
    from app.models import TrackCollection
    from app.services import track_collections

    first = make_track(db_session, "Primo in playlist")
    removed = make_track(db_session, "Da togliere")
    last = make_track(db_session, "Ultimo in playlist")
    collection = TrackCollection(title="Gestibile", description="", revision=0)
    db_session.add(collection)
    db_session.flush()
    for track in (first, removed, last):
        track_collections.add_track(db_session, collection, track, 1)
    db_session.commit()

    response = logged_client.delete(
        f"/api/catalog/collections/{collection.id}/tracks/{removed.id}",
        headers=headers(logged_client),
    )
    assert response.status_code == 200
    assert response.json()["removed"] is True
    db_session.expire_all()
    rows = track_collections.items(db_session, collection.id)
    assert [(row.track_id, row.position) for row in rows] == [
        (first.id, 1),
        (last.id, 2),
    ]


def test_adding_needs_a_session(logged_client, db_session):
    from app.models import TrackCollection

    track = make_track(db_session, "Chiuso")
    collection = TrackCollection(title="Mia", description="", revision=1)
    db_session.add(collection)
    db_session.commit()
    logged_client.cookies.clear()
    refused = logged_client.post(
        f"/api/catalog/collections/{collection.id}/tracks", json={"track_id": track.id}
    )
    assert refused.status_code in (401, 403)


def test_the_command_is_on_the_dossier_and_on_every_row(logged_client, db_session):
    track = make_track(db_session, "Con comando")
    assert f'data-playlist-menu="{track.id}"' in logged_client.get("/").text
    assert (
        f'data-playlist-menu="{track.id}"' in logged_client.get(f"/brani/{track.id}").text
    )
