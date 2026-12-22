"""SIP-0088: on phones the bottom bar holds playlists and the menu."""

from __future__ import annotations

import io
import wave

import pytest

from app.config import get_settings
from app.models import Track, TrackCollection, TrackCollectionItem
from app.services import track_archive as archive

PAGES = ["/", "/raccolte", "/artisti", "/anagrafiche/etichette"]


def _part(page: str, start: str, end: str) -> str:
    return page.split(start, 1)[1].split(end, 1)[0]


@pytest.mark.parametrize("path", PAGES)
def test_the_bar_has_four_entries(logged_client, path):
    page = logged_client.get(path).text
    bar = _part(page, "data-mobile-nav", "</nav>")
    assert 'href="/"' in bar
    assert 'data-sheet-open="playlists"' in bar
    assert "data-new-track" in bar
    assert 'data-sheet-open="menu"' in bar
    assert "/archivio" not in bar


def test_the_current_section_is_marked(logged_client):
    home = _part(logged_client.get("/").text, "data-mobile-nav", "</nav>")
    assert 'aria-current="page"' in home
    lists = _part(logged_client.get("/raccolte").text, "data-mobile-nav", "</nav>")
    entry = _part(lists, 'class="active"', ">")
    assert 'data-sheet-open="playlists"' in entry


def test_the_menu_sheet_has_registries_and_a_protected_sign_out(logged_client):
    page = logged_client.get("/raccolte").text
    menu = _part(page, 'data-sheet="menu"', "</dialog>")
    for href in (
        "/artisti",
        "/anagrafiche/etichette",
        "/anagrafiche/distributori",
        "/anagrafiche/enti",
    ):
        assert f'href="{href}"' in menu
    assert '<form action="/logout" method="post">' in menu
    assert 'name="csrf_token" value="' in menu
    install = _part(menu, "data-sheet-install", ">")
    assert "hidden" in install


def test_the_playlist_sheet_carries_its_labels(logged_client):
    page = logged_client.get("/artisti").text
    sheet = _part(page, 'data-sheet="playlists"', "</dialog>")
    assert 'data-label-play="Ascolta: {title}"' in sheet
    assert "data-sheet-playlists" in sheet
    assert 'href="/raccolte/nuova"' in sheet


def test_the_list_menu_is_still_there_for_desktop(logged_client):
    page = logged_client.get("/").text
    assert '<nav class="list-menu"' in page


# ── API ─────────────────────────────────────────────────────────────────────────


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 4410)
    return out.getvalue()


def test_the_api_lists_playlists_with_playable_tracks(
    logged_client, db_session, user, archive_env
):
    loud = Track(title="Con audio", catalog={"artist": "Duo"})
    mute = Track(title="Senza audio", catalog={})
    collection = TrackCollection(title="Notte")
    db_session.add_all([loud, mute, collection])
    db_session.flush()
    master = archive.store(
        db_session, loud.id, user.id, "master", io.BytesIO(_wav()), "m.wav"
    )
    for position, track in enumerate((loud, mute), start=1):
        db_session.add(
            TrackCollectionItem(
                collection_id=collection.id, track_id=track.id, position=position
            )
        )
    db_session.commit()

    response = logged_client.get("/api/catalog/collections")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    row = next(item for item in response.json() if item["id"] == collection.id)
    assert row["title"] == "Notte"
    assert [track["title"] for track in row["tracks"]] == ["Con audio", "Senza audio"]
    assert row["tracks"][0]["audio_url"] == f"/api/catalog/media/{master.id}/preview"
    assert row["tracks"][1]["audio_url"] is None


def test_the_api_needs_a_session(client):
    assert client.get("/api/catalog/collections").status_code == 401
