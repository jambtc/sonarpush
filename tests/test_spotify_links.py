"""Normalizzazione dei link Spotify (SIP-0011).

Un singolo su Spotify e' un album con dentro una traccia sola: il link che
l'artista condivide dopo una release e' quasi sempre `/album/`. Rifiutarlo
significherebbe rifiutare il caso normale per chi pubblica singoli.
"""

from __future__ import annotations

import pytest

from app.services import spotify

REF_ID = "3izj25sHSPKcTISPmogKhf"


@pytest.mark.parametrize(
    "value",
    [
        f"https://open.spotify.com/track/{REF_ID}",
        # Spotify aggiunge il prefisso di lingua quando copi dal browser.
        f"https://open.spotify.com/intl-it/track/{REF_ID}",
        # E una query string di tracciamento.
        f"https://open.spotify.com/track/{REF_ID}?si=abc123def456",
        f"spotify:track:{REF_ID}",
        f"  https://open.spotify.com/track/{REF_ID}  ",
    ],
)
def test_recognises_track_links(value: str):
    ref = spotify.extract_ref(value)

    assert ref is not None
    assert ref.ref_id == REF_ID
    assert ref.ref_type == "track"


@pytest.mark.parametrize(
    "value",
    [
        f"https://open.spotify.com/album/{REF_ID}",
        f"https://open.spotify.com/intl-it/album/{REF_ID}",
        f"https://open.spotify.com/intl-it/album/{REF_ID}?si=BmRugPQZTMGyyT9TRWOo5w",
        f"spotify:album:{REF_ID}",
    ],
)
def test_recognises_album_links(value: str):
    ref = spotify.extract_ref(value)

    assert ref is not None
    assert ref.ref_id == REF_ID
    assert ref.ref_type == "album"


def test_bare_id_is_read_as_a_track():
    ref = spotify.extract_ref(REF_ID)

    # E' l'unica lettura possibile senza contesto.
    assert ref is not None
    assert ref.ref_type == "track"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        f"https://open.spotify.com/artist/{REF_ID}",
        f"https://open.spotify.com/playlist/{REF_ID}",
        f"https://example.com/track/{REF_ID}",
        "non un link",
        "troppo-corto",
    ],
)
def test_returns_none_for_anything_else(value: str | None):
    assert spotify.extract_ref(value) is None


def test_artist_link_is_not_mistaken_for_a_release():
    # L'id ha lo stesso formato: senza il controllo sul percorso, un link
    # all'artista finirebbe salvato come se fosse una pubblicazione.
    assert spotify.extract_ref(f"open.spotify.com/artist/{REF_ID}") is None


def test_public_url_keeps_the_type():
    assert (
        spotify.public_url(REF_ID, "album")
        == f"https://open.spotify.com/album/{REF_ID}"
    )
    assert (
        spotify.public_url(REF_ID, "track")
        == f"https://open.spotify.com/track/{REF_ID}"
    )


@pytest.mark.parametrize(
    ("ref_id", "ref_type"),
    [(None, "track"), ("", "track"), (REF_ID, None), (REF_ID, "playlist")],
)
def test_public_url_of_an_invalid_reference_is_nothing(
    ref_id: str | None, ref_type: str | None
):
    assert spotify.public_url(ref_id, ref_type) is None
