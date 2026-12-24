"""Le raccomandazioni come passi in Audacity 4 (SIP-0104, fase 4).

Nomi di effetti e parametri dal manuale ufficiale (audacityteam.org/manual,
pagine aggiornate a dicembre 2026):

- Amplify: "Amplification" in dB, "Allow clipping".
- Limiter: "Threshold" e "Output" in dB, "Lookahead", "Release". Il manuale
  non parla di true peak: si tratta come un limiter sui campioni, con mezzo
  dB di margine. "Output" e' il livello a cui il segnale viene riportato:
  se fosse piu' alto di "Threshold" il limiter alzerebbe il volume, quindi i
  due valori coincidono.
- Remove DC offset.
- Loudness Normalization non ha un tetto di true peak: non si usa per i picchi.

Ogni passo dice su quale file lavorare e con che nome esportare. Il WAV
definitivo non si rilavora quando c'e' il progetto di mastering.
"""

from __future__ import annotations

import re
import unicodedata

SAMPLE_PEAK_MARGIN_DB = 0.5

MIX, PREMASTER, MASTER_PROJECT = "mix", "premaster", "master_project"


def _t(key: str, **params) -> dict:
    return {"key": key, "params": params}


def base_name(title: str) -> str:
    """Il nome del brano per i file: minuscolo, senza accenti e spazi."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug[:60] or "brano"


def files(base: str) -> dict[str, str]:
    return {
        MIX: f"{base}-mix.aup4",
        PREMASTER: f"{base}-premaster.wav",
        MASTER_PROJECT: f"{base}-master.aup4",
    }


def _db(value: float) -> str:
    return f"{value:+.1f}"


def _export(base: str, version: int) -> dict:
    return _t(
        "Export as {name}: WAV, stereo, 48000 Hz, Signed 24-bit PCM.",
        name=f"{base}-master-v{version}.wav",
    )


def _amplify(gain: float) -> dict:
    return _t(
        "Effect › Volume and Compression › Amplify: Amplification {gain} dB, "
        "Allow clipping off.",
        gain=_db(gain),
    )


def _limiter(ceiling: float) -> dict:
    level = round(ceiling - SAMPLE_PEAK_MARGIN_DB, 1)
    return _t(
        "Last effect: Effect › Volume and Compression › Limiter, Threshold "
        "{level} dB and Output {level} dB. Same value in both: a higher Output "
        "would raise the volume.",
        level=_db(level),
    )


def _select_all() -> dict:
    return _t("Select the whole track (Ctrl+A).")


def steps(item: dict, title: str, next_version: int, ceiling: float) -> dict | None:
    """Il file, i passi e l'esportazione per una raccomandazione.

    `ceiling` e' il tetto di true peak del profilo, gia' con il margine.
    """
    base = base_name(title)
    names = files(base)
    code = item["code"]
    parameters = item.get("parameters") or {}
    master = names[MASTER_PROJECT]
    export = _export(base, next_version)
    if code in ("peaks_spread", "louder_than_profile", "quieter_than_profile"):
        if "gain_db" not in parameters:
            return None
        body = [_select_all(), _amplify(parameters["gain_db"])]
    elif code == "over_full_scale":
        body = [_select_all(), _amplify(parameters["gain_db"])]
    elif code == "peaks_isolated":
        body = [
            _limiter(parameters["ceiling_dbtp"]),
            _t("Leave Lookahead and Release at their defaults."),
        ]
    elif code == "clipping":
        body = [
            _t("Find the effect or the gain that pushes the master over 0 dB."),
            _limiter(ceiling),
        ]
    elif code == "dc_offset":
        body = [_select_all(), _t("Effect › Volume and Compression › Remove DC offset.")]
    elif code in ("phase", "mono", "balance"):
        return {
            "file": names[MIX],
            "steps": [
                _t(
                    "Check polarity, panning and stereo effects of the tracks."
                    if code != "balance"
                    else "Check the panning of the tracks."
                ),
                _t(
                    "Export {name}: WAV, stereo, 48000 Hz, 32-bit float.",
                    name=names[PREMASTER],
                ),
                _t("Open it in {name} and redo the mastering.", name=master),
            ],
            "export": export,
        }
    else:
        return None
    return {
        "file": master,
        # Senza il progetto di mastering si riparte dal premaster, non dal WAV
        # definitivo: quello e' gia' limitato e ridotto a 24 bit.
        "fallback": _t(
            "No mastering project? Start again from {name}.", name=names[PREMASTER]
        ),
        "steps": body,
        "export": export,
    }
