"""SIP-0092: one repeat button in the list and playlist players."""

from __future__ import annotations

import pytest

from app.models import Track, TrackCollection


@pytest.fixture
def collection(db_session):
    # The track list shows its player only when the catalog has a track.
    db_session.add(Track(title="Un brano", catalog={}))
    row = TrackCollection(title="Notte", description="", revision=1)
    db_session.add(row)
    db_session.commit()
    return row


@pytest.mark.parametrize("path", ["/", "/raccolte", "/scaricati"])
def test_the_player_has_the_repeat_button(logged_client, collection, path):
    page = logged_client.get(path).text
    player = page.split("data-list-player", 1)[1].split("</aside>", 1)[0]
    assert "data-player-repeat" in player
    assert 'class="ghost" data-player-toggle' in player
    assert 'data-play="Ascolta"' in player and 'data-pause="Pausa"' in player
    assert 'aria-label="Posizione di ascolto"' in player
    assert 'data-repeat="off"' in player
    assert 'aria-pressed="false"' in player
    for label in (
        "Ripetizione disattivata",
        "Ripeti il brano",
        "Ripeti la playlist",
        "Ripeti l&#39;elenco",
    ):
        assert label in player, label


def test_both_repeat_icons_exist():
    from pathlib import Path

    icons = Path("app/static/icons.svg").read_text()
    assert 'id="repeat"' in icons
    assert 'id="repeat-one"' in icons
