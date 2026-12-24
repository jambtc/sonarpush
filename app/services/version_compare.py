"""Confronto tra due versioni master dello stesso brano (SIP-0104, fase 6).

Solo differenze misurate: nessuna versione e' "migliore". Per l'ascolto A/B
la piu' forte si abbassa fino al loudness dell'altra, cosi' il volume non
decide al posto dell'orecchio; i file non si toccano.
"""

from __future__ import annotations

from typing import Any

# (chiave, etichetta inglese, unita', decimali)
ROWS = (
    ("integrated", "Integrated loudness", "LUFS", 1),
    ("true_peak", "True peak", "dBTP", 2),
    ("sample_peak", "Sample peak", "dBFS", 2),
    ("lra", "Loudness range", "LU", 1),
    ("crest", "Crest factor", "dB", 1),
    ("correlation", "Stereo correlation", "", 2),
    ("mono", "Change in mono", "dB", 1),
)


def _value(media: dict, key: str) -> float | None:
    measure = media.get("loudness") or {}
    metrics = media.get("metrics") or {}
    level = metrics.get("loudness") or {}
    stereo = metrics.get("stereo") or {}
    values = {
        "integrated": measure.get("integrated_lufs", level.get("integrated_lufs")),
        # Il 4x sul file intero vale piu' di quello di loudnorm (fase 1).
        "true_peak": metrics.get("true_peak_dbtp", measure.get("true_peak_dbtp")),
        "sample_peak": metrics.get("sample_peak_dbfs"),
        "lra": measure.get("lra_lu", level.get("lra_lu")),
        "crest": metrics.get("crest_factor_db"),
        "correlation": stereo.get("correlation"),
        "mono": stereo.get("mono_change_db"),
    }
    value = values[key]
    return float(value) if value is not None else None


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def pick(
    masters: list[dict], studio: dict | None, a_raw: str | None, b_raw: str | None
) -> tuple[dict, dict] | None:
    """Le due versioni da confrontare; quelle chieste se valide.

    Senza scelta: l'originale contro il master attivo, oppure le ultime due.
    """
    available = sorted(
        (row for row in masters if row["available"]), key=lambda row: row["version"]
    )
    if len(available) < 2:
        return None
    by_id = {row["id"]: row for row in available}
    a, b = by_id.get(_int(a_raw) or 0), by_id.get(_int(b_raw) or 0)
    if a is not None and b is not None and a is not b:
        return a, b
    active = next((row for row in available if row["selected_master"]), None)
    b = active or available[-1]
    original = (studio or {}).get("original")
    a = by_id.get(original["id"]) if original else None
    if a is None or a is b:
        before = [row for row in available if row["version"] < b["version"]]
        a = before[-1] if before else next(row for row in available if row is not b)
    return a, b


def _listening(a: float | None, b: float | None) -> dict[str, Any]:
    """Guadagni per l'ascolto: solo attenuazioni, mai un aumento che saturi."""
    if a is None or b is None:
        return {"a_db": 0.0, "b_db": 0.0, "matched": False, "lowered": None}
    quieter = min(a, b)
    gains = {"a_db": round(quieter - a, 1), "b_db": round(quieter - b, 1)}
    lowered = "a" if gains["a_db"] < 0 else "b" if gains["b_db"] < 0 else None
    return {**gains, "matched": True, "lowered": lowered}


def compare(a: dict, b: dict) -> dict[str, Any]:
    rows = []
    for key, label, unit, digits in ROWS:
        left, right = _value(a, key), _value(b, key)
        rows.append(
            {
                "key": key,
                "label": label,
                "unit": unit,
                "digits": digits,
                "a": left,
                "b": right,
                "delta": round(right - left, digits)
                if left is not None and right is not None
                else None,
            }
        )
    bands_a = {row["key"]: row for row in (a.get("metrics") or {}).get("bands", [])}
    bands = []
    for row in (b.get("metrics") or {}).get("bands", []):
        other = bands_a.get(row["key"])
        if other is None or row["level_db"] is None or other["level_db"] is None:
            continue
        bands.append(
            {
                **row,
                "a": other["level_db"],
                "b": row["level_db"],
                "delta": round(row["level_db"] - other["level_db"], 1),
            }
        )
    return {
        "a": a,
        "b": b,
        "rows": rows,
        "overs": {"a": a.get("overs"), "b": b.get("overs")},
        "bands": bands,
        "listening": _listening(_value(a, "integrated"), _value(b, "integrated")),
    }


def build(
    masters: list[dict], studio: dict | None, a_raw: str | None, b_raw: str | None
) -> dict[str, Any] | None:
    pair = pick(masters, studio, a_raw, b_raw)
    if pair is None:
        return None
    result = compare(*pair)
    result["choices"] = sorted(
        (row for row in masters if row["available"]),
        key=lambda row: row["version"],
        reverse=True,
    )
    return result
