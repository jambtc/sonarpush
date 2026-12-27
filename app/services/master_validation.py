"""Stato di validazione tecnica di una versione master (SIP-0104, fase 7).

Tre livelli, tenuti separati perche' non pesano uguale:

- requisiti tecnici obbligatori: formato consegnabile, niente clipping,
  true peak non sopra 0 dBTP. Se uno manca, il file ha un problema vero;
- riferimento delle piattaforme: la normalizzazione di Spotify e simili.
  Le piattaforme correggono il volume da sole, quindi e' un'informazione;
- preferenze artistiche: il profilo di genere scelto per il brano.

Lo stato aiuta a decidere ma non decide: la scelta del master resta
all'autore, come con "usa questo come master".
"""

from __future__ import annotations

from typing import Any

from app.services import loudness

READY = "ready"
NOTES = "notes"
FIX = "fix"
ISSUE = "issue"

LABELS = {
    READY: "Validated",
    NOTES: "Validated with notes",
    FIX: "Needs correction",
    ISSUE: "Needs correction",
}

# Codici dei consigli che parlano del profilo di genere, non del file.
PROFILE_CODES = {"louder_than_profile", "quieter_than_profile", "narrow_dynamics"}


def _check(key: str, ok: bool | None, label: str, **params: Any) -> dict:
    return {"key": key, "ok": ok, "label": label, "params": params}


def _mandatory(media: dict, metrics: dict | None, measure: dict | None) -> list[dict]:
    lossless = media.get("lossless") or {}
    status = lossless.get("status")
    checks = [
        _check(
            "format",
            None if status in (None, "da_verificare") else status == "eleggibile",
            "Lossless format, at least 16 bit and 44.1 kHz",
        )
    ]
    if metrics:
        clipping = metrics.get("clipping") or {}
        clipped = (clipping.get("runs") or 0) + (metrics.get("over_full_scale") or 0)
        checks.append(_check("clipping", clipped == 0, "No clipping"))
    true_peak = (metrics or {}).get("true_peak_dbtp")
    if true_peak is None and measure:
        true_peak = measure.get("true_peak_dbtp")
    checks.append(
        _check(
            "over_zero",
            None if true_peak is None else true_peak <= 0.0,
            "True peak not above 0 dBTP",
        )
    )
    return checks


def _platform(metrics: dict | None, measure: dict | None) -> list[dict]:
    reference = loudness.profile()
    target = reference["target_lufs"]
    tolerance = reference["tolerance_lufs"]
    ceiling = reference["true_peak_ceiling_dbtp"]
    integrated = (measure or {}).get("integrated_lufs")
    if integrated is None and metrics:
        integrated = (metrics.get("loudness") or {}).get("integrated_lufs")
    true_peak = (metrics or {}).get(
        "true_peak_dbtp", (measure or {}).get("true_peak_dbtp")
    )
    return [
        _check(
            "platform_loudness",
            None if integrated is None else abs(integrated - target) <= tolerance,
            "Loudness near {target} LUFS",
            target=f"{target:.0f}",
        ),
        _check(
            "platform_peak",
            None if true_peak is None else true_peak <= ceiling,
            "True peak up to {ceiling} dBTP",
            ceiling=f"{ceiling:.1f}",
        ),
    ]


def _artistic(advice: list[dict], profile_name: str) -> list[dict]:
    off = [item for item in advice if item["code"] in PROFILE_CODES]
    return [
        _check(
            "profile",
            not off,
            "Within the {profile} reference",
            profile=profile_name,
        )
    ]


def assess(
    media: dict,
    metrics: dict | None,
    measure: dict | None,
    advice: list[dict],
    profile_name: str,
) -> dict | None:
    """Lo stato della versione, con i tre livelli; None senza misure."""
    if metrics is None and measure is None:
        return None
    levels = {
        "mandatory": _mandatory(media, metrics, measure),
        "platform": _platform(metrics, measure),
        "artistic": _artistic(advice, profile_name),
    }
    severities = {item["severity"] for item in advice}
    if any(check["ok"] is False for check in levels["mandatory"]) or (
        "relevant" in severities
    ):
        state = ISSUE
    elif "recommended" in severities:
        state = FIX
    elif "observation" in severities or any(
        check["ok"] is False for check in levels["platform"] + levels["artistic"]
    ):
        state = NOTES
    else:
        state = READY
    passed = state in (READY, NOTES)
    complete = bool(metrics) and all(
        check["ok"] is not None for check in levels["mandatory"]
    )
    return {
        "state": state,
        "validated": passed and complete,
        "label": "Incomplete measurements" if passed and not complete else LABELS[state],
        "levels": levels,
    }
