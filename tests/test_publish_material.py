"""SIP-0037: il materiale per pubblicare a mano, raccolto in un punto solo."""

from __future__ import annotations

import io
import re
import subprocess

import pytest

from app.api.catalog import publish_material
from app.config import get_settings
from app.models import Campaign, ContentDraft, JobState, Platform, Track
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
def mp4_bytes(archive_env):
    path = archive_env / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=540x960:r=24",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def jpeg_bytes(archive_env):
    path = archive_env / "foto.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=1200x1200",
            "-frames:v",
            "1",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def wav_bytes(archive_env):
    path = archive_env / "master.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


@pytest.fixture
def track(db_session):
    row = Track(title="Un nuovo giorno", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def _draft(session, track_id, platform=None, **fields):
    campaign = session.query(Campaign).filter_by(track_id=track_id).first()
    if campaign is None:
        campaign = Campaign(track_id=track_id, name="Testo", state=JobState.DONE)
        session.add(campaign)
        session.flush()
    row = ContentDraft(
        campaign_id=campaign.id,
        platform=platform,
        generated_by="template",
        approved=False,
        **fields,
    )
    session.add(row)
    session.commit()
    return row


# ── un testo solo ───────────────────────────────────────────────────────────


def test_the_text_is_hook_caption_and_hashtags_in_one_block(db_session, track):
    _draft(
        db_session,
        track.id,
        hook="Ho scritto questo pezzo di notte",
        caption="Racconto lungo",
        hashtags="#indie",
    )
    kit = publish_material(db_session, track)
    assert kit["text"] == "Ho scritto questo pezzo di notte\n\nRacconto lungo\n\n#indie"
    assert kit["has_text"] is True


def test_a_text_has_no_destination(db_session, track):
    """Un testo che vale ovunque non ne ha una, e non se ne inventa."""
    row = _draft(db_session, track.id, hook="h", caption="c")
    assert row.platform is None
    assert publish_material(db_session, track)["has_text"] is True


def test_the_most_recent_text_wins(db_session, track):
    _draft(db_session, track.id, hook="vecchio", caption="c")
    _draft(db_session, track.id, hook="recente", caption="c")
    assert "recente" in publish_material(db_session, track)["text"]


def test_texts_archived_with_a_destination_are_still_readable(db_session, track):
    """Quando sono stati prodotti la destinazione ce l'avevano davvero."""
    _draft(db_session, track.id, Platform.TIKTOK, hook="vecchia bozza", caption="c")
    assert "vecchia bozza" in publish_material(db_session, track)["text"]


def test_a_missing_text_is_declared_instead_of_invented(db_session, track):
    kit = publish_material(db_session, track)
    assert kit["has_text"] is False
    assert kit["text"] == ""


# ── link ────────────────────────────────────────────────────────────────────


def test_the_smartlink_wins_over_the_spotify_link(db_session, track):
    track.smartlink_url = "https://li.nk/brano"
    track.spotify_ref_id = "4tCkhWNnmoccZgYeZ1w"
    track.spotify_ref_type = "track"
    db_session.commit()
    kit = publish_material(db_session, track)
    assert kit["link"] == "https://li.nk/brano"
    assert kit["text"].endswith("https://li.nk/brano")


def test_without_a_smartlink_the_spotify_link_is_used(db_session, track):
    track.spotify_ref_id = "4tCkhWNnmoccZgYeZ1w"
    track.spotify_ref_type = "track"
    db_session.commit()
    assert "open.spotify.com" in publish_material(db_session, track)["link"]


def test_without_any_link_the_text_carries_none(db_session, track):
    _draft(db_session, track.id, hook="solo hook", caption="")
    kit = publish_material(db_session, track)
    assert kit["link"] == ""
    assert kit["text"] == "solo hook"


# ── materiale ───────────────────────────────────────────────────────────────


def test_images_and_videos_are_all_there(db_session, user, track, mp4_bytes, jpeg_bytes):
    video = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    photo = archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(jpeg_bytes), "scatto.jpg"
    )
    media = publish_material(db_session, track)["media"]
    assert {row["id"] for row in media} == {video.id, photo.id}
    assert {row["label"] for row in media} == {"Video", "Immagine"}


def test_no_file_appears_twice(db_session, user, track, mp4_bytes):
    """Stavano dentro un ciclo per destinazione: quattro volte gli stessi."""
    archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    media = publish_material(db_session, track)["media"]
    assert len({row["id"] for row in media}) == len(media)


def test_a_video_declares_its_measures(db_session, user, track, mp4_bytes):
    archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    row = publish_material(db_session, track)["media"][0]
    assert (row["width"], row["height"]) == (540, 960)
    assert row["duration"]


def test_a_deleted_file_disappears(db_session, user, track, mp4_bytes):
    media = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    archive.delete(db_session, media, user.id)
    assert publish_material(db_session, track)["media"] == []


def test_audio_is_not_material_to_publish(db_session, user, track, wav_bytes):
    archive.store(db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav")
    assert publish_material(db_session, track)["media"] == []


# ── miniature ───────────────────────────────────────────────────────────────


def test_a_video_has_a_thumbnail(logged_client, db_session, user, track, mp4_bytes):
    """Il primo fotogramma, dallo stesso meccanismo delle copertine."""
    media = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    db_session.commit()
    got = logged_client.get(f"/api/catalog/media/{media.id}/thumbnail")
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/jpeg"
    assert len(got.content) > 500


def test_a_master_has_no_thumbnail(logged_client, db_session, user, track, wav_bytes):
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav_bytes), "m.wav"
    )
    db_session.commit()
    got = logged_client.get(f"/api/catalog/media/{media.id}/thumbnail")
    assert got.status_code == 404


def test_a_thumbnail_needs_a_session(logged_client, db_session, user, track, mp4_bytes):
    media = archive.store(
        db_session, track.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4"
    )
    db_session.commit()
    logged_client.cookies.clear()
    got = logged_client.get(f"/api/catalog/media/{media.id}/thumbnail")
    assert got.status_code == 401


# ── la scheda ───────────────────────────────────────────────────────────────


def _promo(page: str) -> str:
    return page.split('id="promozione"', 1)[1].split("</section>", 1)[0]


def test_the_dossier_shows_one_text_and_one_gallery(
    logged_client, db_session, user, mp4_bytes
):
    row = Track(title="In promozione", catalog={})
    db_session.add(row)
    db_session.commit()
    _draft(db_session, row.id, hook="Ho scritto questo pezzo", caption="Racconto")
    archive.store(db_session, row.id, user.id, "video", io.BytesIO(mp4_bytes), "clip.mp4")
    db_session.commit()
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert promo.count("data-publish-text") == 1
    assert promo.count("data-publish-copy") == 1
    assert "Ho scritto questo pezzo" in promo
    assert "/thumbnail" in promo
    assert "Scarica Video" in promo
    assert "Copia post" in promo
    # Nessuna destinazione da scegliere.
    for gone in ("YouTube", "TikTok", "Instagram", "Facebook"):
        assert gone not in promo, gone


def test_approval_is_not_shown(logged_client, db_session):
    """L'autore ha dichiarato di non usarla."""
    row = Track(title="Senza approvazione", catalog={})
    db_session.add(row)
    db_session.commit()
    _draft(db_session, row.id, hook="h", caption="c")
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert "approvat" not in promo.lower()


def test_without_material_the_panel_says_where_to_load_it(logged_client, db_session):
    row = Track(title="Vuoto", catalog={})
    db_session.add(row)
    db_session.commit()
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert "Racconta la storia del brano" in promo
    assert "Nessun materiale in archivio" in promo
    assert "data-publish-copy" not in promo
    # Il comando per produrlo resta, ed e' l'unica cosa che serve.
    assert "data-generate-text" in promo


def test_a_link_alone_is_not_a_text_to_publish(logged_client, db_session):
    """Col solo link la scheda offriva una casella che conteneva quello."""
    row = Track(
        title="Con link", catalog={}, spotify_ref_id="4tCk", spotify_ref_type="track"
    )
    db_session.add(row)
    db_session.commit()
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert "Racconta la storia del brano" in promo
    assert "data-publish-text" in promo
    assert "open.spotify.com" in promo


def test_the_panel_no_longer_sends_to_the_guided_path(logged_client, db_session):
    row = Track(title="Senza percorso", catalog={})
    db_session.add(row)
    db_session.commit()
    assert "/lavorazione" not in _promo(logged_client.get(f"/brani/{row.id}").text)


def test_every_panel_stays_a_sibling_of_the_others(logged_client, db_session):
    """Un pannello annidato in un altro e' irraggiungibile: sparisce con lui."""
    row = Track(title="Senza stem", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    body = page.split('class="dossier-panels"', 1)[1]
    depth = 0
    depths = {}
    for match in re.finditer(r'<section(?:\s[^>]*id="([\w-]+)")?[^>]*>|</section>', body):
        if match.group(0).startswith("</"):
            depth -= 1
            if depth < 0:
                break
        else:
            if match.group(1):
                depths.setdefault(match.group(1), depth)
            depth += 1
    panels = [
        "dati", "diritti", "documentazione", "file", "foto", "video", "materiali",
        "release", "identificativi", "promozione", "concludi",
    ]
    photos = body.split('<section id="foto"', 1)[1].split("</section>", 1)[0]
    assert 'id="copertina"' in photos
    assert {name: depths.get(name) for name in panels} == dict.fromkeys(panels, 0)


# ── generazione ─────────────────────────────────────────────────────────────


def test_the_text_is_written_from_here(logged_client, db_session):
    row = Track(title="Da scrivere", catalog={})
    db_session.add(row)
    db_session.commit()
    got = logged_client.post(
        f"/api/catalog/tracks/{row.id}/testo",
        json={},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    assert got.status_code == 200, got.text
    assert got.json()["job_id"]


def test_writing_a_text_needs_a_session(logged_client, db_session):
    row = Track(title="Da scrivere", catalog={})
    db_session.add(row)
    db_session.commit()
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    logged_client.cookies.clear()
    got = logged_client.post(
        f"/api/catalog/tracks/{row.id}/testo", json={}, headers=headers
    )
    assert got.status_code in (401, 403), got.status_code


def test_the_script_and_the_panel_agree_on_their_hooks(logged_client, db_session):
    """Rinominando il contenitore la copia era rimasta senza ascoltatore."""
    from pathlib import Path

    row = Track(title="Con testo", catalog={})
    db_session.add(row)
    db_session.commit()
    _draft(db_session, row.id, hook="h", caption="c")
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    script = Path("app/static/catalog.js").read_text()
    for hook in (
        "data-publish-block",
        "data-publish-copy",
        "data-publish-text",
        "data-publish-feedback",
        "data-generate-text",
    ):
        assert hook in promo, f"{hook} manca nel pannello"
        assert hook.replace("data-", "").replace("-", "") in script.lower().replace(
            "-", ""
        ), f"{hook} manca nello script"


def test_a_finished_generation_leaves_no_progress_bar(logged_client, db_session):
    """Uno 0% e la fase di un lavoro concluso sono rumore, non stato."""
    row = Track(title="Gia' scritto", catalog={})
    db_session.add(row)
    db_session.commit()
    _draft(db_session, row.id, hook="h", caption="c")
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert "progressbar" not in promo


def test_the_promotion_button_opens_the_tab_not_the_guided_path(
    logged_client, db_session
):
    """Portava fuori dalla scheda, al percorso in via di rimozione."""
    row = Track(title="Senza percorso", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    assert 'data-goto-tab="promozione">Apri Promozione' in page
    assert 'id="promozione" class="panel dossier-panel"' in page


# ── indicazioni per la scrittura ────────────────────────────────────────────


def test_the_brief_reaches_the_campaign(logged_client, db_session):
    """Era l'ultima cosa che vivesse solo nel percorso guidato."""
    row = Track(title="Da scrivere", catalog={})
    db_session.add(row)
    db_session.commit()
    logged_client.post(
        f"/api/catalog/tracks/{row.id}/testo",
        json={"brief": "malinconico, scritto di notte"},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    campaign = (
        db_session.query(Campaign)
        .filter_by(track_id=row.id)
        .order_by(Campaign.id.desc())
        .first()
    )
    assert campaign.brief == "malinconico, scritto di notte"


def test_an_empty_brief_is_not_stored_as_an_empty_string(logged_client, db_session):
    row = Track(title="Senza indicazioni", catalog={})
    db_session.add(row)
    db_session.commit()
    logged_client.post(
        f"/api/catalog/tracks/{row.id}/testo",
        json={"brief": "   "},
        headers={"X-CSRF-Token": _csrf_from(logged_client.get("/").text)},
    )
    campaign = (
        db_session.query(Campaign)
        .filter_by(track_id=row.id)
        .order_by(Campaign.id.desc())
        .first()
    )
    assert campaign.brief is None


def test_the_brief_comes_back_next_time(db_session, track):
    db_session.add(
        Campaign(
            track_id=track.id,
            name="Testo",
            brief="tono malinconico",
            state=JobState.DONE,
        )
    )
    db_session.commit()
    assert publish_material(db_session, track)["brief"] == "tono malinconico"


def test_without_a_brief_the_field_is_empty(db_session, track):
    assert publish_material(db_session, track)["brief"] == ""


def test_the_panel_offers_the_brief_field(logged_client, db_session):
    row = Track(title="Con indicazioni", catalog={})
    db_session.add(row)
    db_session.commit()
    promo = _promo(logged_client.get(f"/brani/{row.id}").text)
    assert "data-publish-brief" in promo
    assert "data-publish-save" in promo
    assert "facoltativo" in promo


def test_one_command_saves_brief_and_edited_publication_text(
    logged_client, db_session, track
):
    _draft(db_session, track.id, hook="Generato", caption="Prima versione")
    track.smartlink_url = "https://example.test/ascolta"
    db_session.commit()
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}

    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/promotion-copy",
        json={"brief": "Racconta il viaggio", "text": "Testo rifinito a mano"},
        headers=headers,
    )

    assert response.status_code == 200
    kit = publish_material(db_session, track)
    assert kit["brief"] == "Racconta il viaggio"
    assert kit["text"] == "Testo rifinito a mano"
    assert db_session.query(ContentDraft).filter_by(generated_by="manual").count() == 1

    response = logged_client.put(
        f"/api/catalog/tracks/{track.id}/promotion-copy",
        json={"brief": "", "text": "Seconda revisione"},
        headers=headers,
    )
    assert response.status_code == 200
    db_session.expire_all()
    assert publish_material(db_session, track)["brief"] == ""
    assert publish_material(db_session, track)["text"] == "Seconda revisione"
    assert db_session.query(ContentDraft).filter_by(generated_by="manual").count() == 1
