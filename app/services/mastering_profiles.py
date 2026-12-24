"""Profili di mastering per genere e destinazione (SIP-0104, fase 2).

Un profilo e' un riferimento artistico, non un requisito di pubblicazione:
dice in che intervallo di loudness il brano suona "di genere" e quale tetto
di true peak tenere. Il riferimento di piattaforma (SIP-0024, Spotify -14 LUFS)
resta quello della normalizzazione e della riga di stato: le due cose sono
distinte e la pagina le presenta distinte.

I valori sono punti di partenza. Il profilo Personalizzato li lascia scegliere
brano per brano.
"""

from __future__ import annotations

import math

# Spotify consiglia -2 dBTP per i master piu' forti di -14 LUFS: la
# conversione in formato compresso aggiunge picchi in proporzione al livello.
LOUD_MASTER_CEILING = -2.0
DEFAULT_CEILING = -1.0

DEFAULT_ID = "streaming"
CUSTOM_ID = "custom"

# id -> (nome, loudness minimo, loudness massimo, tetto true peak, LRA minima
# indicativa o None). La LRA non e' mai una soglia: sotto il valore la pagina
# chiede di ascoltare, non di intervenire.
BUILT_IN: dict[str, tuple[str, float, float, float, float | None]] = {
    "jazz_fusion": ("Jazz / Jazz Fusion", -16.0, -14.0, DEFAULT_CEILING, 5.0),
    "acoustic": ("Acoustic / Instrumental", -18.0, -14.0, DEFAULT_CEILING, 6.0),
    "classical": ("Classical", -23.0, -16.0, DEFAULT_CEILING, 8.0),
    "pop_rock": ("Pop / Rock", -12.0, -8.0, LOUD_MASTER_CEILING, None),
    "electronic": ("Electronic", -10.0, -7.0, LOUD_MASTER_CEILING, None),
    DEFAULT_ID: ("Generic streaming", -15.0, -13.0, DEFAULT_CEILING, None),
}

LIMITS = {
    "loudness_min": (-30.0, -5.0),
    "loudness_max": (-30.0, -5.0),
    "true_peak_ceiling": (-6.0, 0.0),
}


class ProfileError(ValueError):
    pass


def _built_in(profile_id: str) -> dict:
    name, low, high, ceiling, lra = BUILT_IN[profile_id]
    return {
        "id": profile_id,
        "name": name,
        "loudness_min": low,
        "loudness_max": high,
        "true_peak_ceiling": ceiling,
        "lra_min": lra,
    }


def choices() -> list[dict]:
    return [_built_in(key) for key in BUILT_IN] + [{"id": CUSTOM_ID, "name": "Custom"}]


def validate(raw: dict | None) -> dict | None:
    """La scelta salvata sul brano: un profilo noto, o valori personali."""
    if not raw:
        return None
    profile_id = raw.get("id")
    if profile_id in BUILT_IN:
        return {"id": profile_id}
    if profile_id != CUSTOM_ID:
        raise ProfileError("Profilo sconosciuto.")
    values = {}
    for key, (low, high) in LIMITS.items():
        try:
            value = float(raw[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProfileError("Valori del profilo mancanti.") from exc
        if not math.isfinite(value) or not low <= value <= high:
            raise ProfileError("Valori del profilo fuori intervallo.")
        values[key] = round(value, 1)
    if values["loudness_min"] > values["loudness_max"]:
        raise ProfileError("Il loudness minimo supera il massimo.")
    return {"id": CUSTOM_ID, **values}


def resolve(saved: dict | None) -> dict:
    """Il profilo in uso per un brano, con tutti i valori."""
    try:
        choice = validate(saved)
    except ProfileError:
        choice = None
    if choice is None:
        return {**_built_in(DEFAULT_ID), "chosen": False}
    if choice["id"] == CUSTOM_ID:
        return {**choice, "name": "Custom", "lra_min": None, "chosen": True}
    return {**_built_in(choice["id"]), "chosen": True}
