"""Utilita' Spotify (SIP-0011).

Per ora solo normalizzazione dei link: l'ingest delle metriche arrivera' con
le credenziali della Web API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Un singolo su Spotify e' un *album* con dentro una traccia sola: il link che
# l'artista ha sotto mano dopo una release e' quasi sempre `/album/`, non
# `/track/`. Accettarne solo uno dei due significa rifiutare il caso normale.
SUPPORTED_TYPES = ("track", "album")

_SPOTIFY_REF = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?(track|album)/|spotify:(track|album):)"
    r"([A-Za-z0-9]{22})"
)
_BARE_ID = re.compile(r"[A-Za-z0-9]{22}")


@dataclass(frozen=True)
class SpotifyRef:
    ref_id: str
    ref_type: str

    @property
    def url(self) -> str:
        return f"https://open.spotify.com/{self.ref_type}/{self.ref_id}"


def extract_ref(value: str | None) -> SpotifyRef | None:
    """Estrae id e tipo da un link Spotify, o `None` se non ce n'e' uno.

    Accetta anche un id nudo, interpretato come traccia: e' l'unica lettura
    possibile, e chi incolla un id senza contesto di solito ha copiato quello
    di un brano.
    """
    if not value:
        return None

    candidate = value.strip()

    match = _SPOTIFY_REF.search(candidate)
    if match:
        ref_type = match.group(1) or match.group(2)
        return SpotifyRef(ref_id=match.group(3), ref_type=ref_type)

    if _BARE_ID.fullmatch(candidate):
        return SpotifyRef(ref_id=candidate, ref_type="track")

    return None


def public_url(ref_id: str | None, ref_type: str | None) -> str | None:
    if not ref_id or ref_type not in SUPPORTED_TYPES:
        return None
    return f"https://open.spotify.com/{ref_type}/{ref_id}"
