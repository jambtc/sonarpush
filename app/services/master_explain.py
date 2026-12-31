"""Spiegazione a parole delle misure di un master (SIP-0104, fase 8).

L'LLM non misura e non decide: riceve misure, stato e consigli gia'
calcolati e li racconta come a un musicista. Tutto il resto della pagina
funziona senza. Una risposta che cita un valore in dB o LUFS che non c'e'
fra le misure viene scartata: meglio nessuna spiegazione che una inventata.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

from app.agents.llm import generate
from app.services.generation import digest


def input_key(media: dict, profile: dict) -> str:
    """Bind generated prose to the exact version, analysis and effective profile."""
    fields = ("id", "version", "sha256", "technical", "metrics", "metrics_revision",
              "loudness", "advice", "validation", "overs", "lossless")
    return digest(["explanation-v2", {key: media.get(key) for key in fields}, profile])


def comparison_key(cmp: dict, profile: dict) -> str:
    return digest([input_key(cmp["a"], profile), input_key(cmp["b"], profile)])


def current(result: dict | None, key: str) -> dict | None:
    """Old or stale prose remains stored but is never presented as current."""
    if not result or result.get("input_key") != key:
        return None
    if not result.get("text") or not result.get("created_at"):
        return None
    return result


MAX_WORDS = 160
TOLERANCE = 0.051
NUMBER = re.compile(r"[-+\u2212]?\d+(?:[.,]\d+)?")
# Un numero seguito da un'unita' di misura del suono e' una misura.
MEASURE = re.compile(r"([-+\u2212]?\d+(?:[.,]\d+)?)\s*(?:dBTP|dBFS|dB|LUFS|LU)\b")

Translate = Callable[[dict], str]


class ExplainError(RuntimeError):
    """La spiegazione non e' utilizzabile."""


def _number(raw: str) -> float:
    return float(raw.replace("\u2212", "-").replace(",", "."))


def _fmt(value: float | None, digits: int, unit: str) -> str | None:
    return None if value is None else f"{value:.{digits}f} {unit}".strip()


def facts(media: dict, profile: dict, tx: Translate) -> str:
    """Le misure e i consigli, in righe semplici: l'unica fonte dell'LLM."""
    metrics = media.get("metrics") or {}
    measure = media.get("loudness") or {}
    level = metrics.get("loudness") or {}
    stereo = metrics.get("stereo") or {}
    clipping = metrics.get("clipping") or {}
    integrated = measure.get("integrated_lufs", level.get("integrated_lufs"))
    lra = measure.get("lra_lu", level.get("lra_lu"))
    true_peak = metrics.get("true_peak_dbtp", measure.get("true_peak_dbtp"))
    values = [
        ("Loudness integrato", _fmt(integrated, 1, "LUFS")),
        ("Gamma di loudness (LRA)", _fmt(lra, 1, "LU")),
        ("True peak", _fmt(true_peak, 2, "dBTP")),
        ("Picco di campione", _fmt(metrics.get("sample_peak_dbfs"), 2, "dBFS")),
        ("Crest factor", _fmt(metrics.get("crest_factor_db"), 1, "dB")),
        ("RMS", _fmt(metrics.get("rms_dbfs"), 1, "dBFS")),
        ("Correlazione stereo", _fmt(stereo.get("correlation"), 2, "")),
        ("Variazione in mono", _fmt(stereo.get("mono_change_db"), 1, "dB")),
        (
            "Punti di clipping",
            str(clipping.get("runs", 0)) if metrics else None,
        ),
    ]
    lines = [f"Versione: v{media['version']}"]
    lines += [f"{name}: {value}" for name, value in values if value is not None]
    lines.append(
        f"Profilo scelto: {tx({'key': profile['name'], 'params': {}})}, "
        f"da {profile['loudness_min']:.0f} a {profile['loudness_max']:.0f} LUFS, "
        f"tetto {profile['true_peak_ceiling']:.1f} dBTP"
    )
    bands = [
        f"{tx({'key': band['name'], 'params': {}})} {band['level_db']:.1f} dB"
        for band in metrics.get("bands", [])
        if band.get("level_db") is not None
    ]
    if bands:
        lines.append(
            "Energia per banda (0 dB = la banda piu' forte): " + "; ".join(bands)
        )
    validation = media.get("validation")
    if validation:
        lines.append(f"Stato: {tx({'key': validation['label'], 'params': {}})}")
    advice = media.get("advice") or []
    if advice:
        lines.append("Consigli calcolati:")
        for item in advice:
            parts = [tx(item["title"]) + "."]
            for field in ("description", "measured", "desired", "action"):
                if item.get(field):
                    parts.append(tx(item[field]))
            expected = item.get("expected") or {}
            if expected.get("true_peak_dbtp") is not None:
                peak = expected["true_peak_dbtp"]
                after = f"Stima da verificare: true peak {peak:.2f} dBTP"
                if expected.get("integrated_lufs") is not None:
                    after += f", loudness {expected['integrated_lufs']:.1f} LUFS"
                parts.append(after + ".")
            lines.append("- " + " ".join(parts))
    else:
        lines.append("Consigli calcolati: nessuno.")
    return "\n".join(lines)


_PLAIN_LANGUAGE = (
    "- Spiega ogni termine tecnico al primo uso con parole comuni.\n"
    "- Parla di LRA solo se misurata. Indica quanto varia il volume percepito "
    "nel brano. Una LRA più bassa non significa che la musica sia più calma "
    "o il master migliore. Non fissare una soglia ideale.\n"
)


def prompt(fact_lines: str) -> str:
    return (
        "Sei un tecnico del suono che spiega a un musicista lo stato tecnico del "
        "suo master, prima della pubblicazione. Scrivi in italiano semplice, da "
        "musicista a musicista.\n"
        "Regole:\n"
        f"{_PLAIN_LANGUAGE}"
        "- Usa solo i dati qui sotto. Se citi un numero, scrivilo come e' scritto "
        "qui. Non aggiungere misure, stime o valori nuovi.\n"
        "- Non dire quale strumento causa un problema: dal master stereo non si "
        "puo' sapere.\n"
        "- Non proporre correzioni diverse dai consigli calcolati. Se non ci sono "
        "consigli, dillo.\n"
        "- Se ci sono consigli, parti dal primo consiglio calcolato e spiega "
        "perché ha la precedenza e cosa ascoltare, senza ripetere la lista.\n"
        "- Il profilo e i riferimenti delle piattaforme sono indicazioni, non "
        "obblighi. Piu' forte non vuol dire migliore.\n"
        "- Chiudi ricordando che la scelta finale e' del musicista.\n"
        f"- Al massimo {MAX_WORDS - 30} parole, due o tre paragrafi brevi, niente "
        "elenchi e niente titoli.\n\n"
        f"Dati:\n{fact_lines}\n"
    )


def invented_values(text: str, fact_lines: str) -> list[str]:
    """Valori in dB o LUFS del testo che non compaiono fra i dati."""
    known = [_number(raw) for raw in NUMBER.findall(fact_lines)]
    known += [abs(value) for value in known]
    return [
        raw
        for raw in MEASURE.findall(text)
        if not any(abs(_number(raw) - value) <= TOLERANCE for value in known)
    ]


def _written(fact_lines: str, request: str) -> str:
    """Il testo dell'LLM, scartato se vuoto, lunghissimo o con valori nuovi."""
    text = generate(request).strip()
    if not text:
        raise ExplainError("Spiegazione vuota: riprova.")
    words = text.split()
    if len(words) > MAX_WORDS * 2:
        raise ExplainError("Spiegazione troppo lunga: riprova.")
    if invented_values(text, fact_lines):
        raise ExplainError(
            "La spiegazione citava valori che non sono fra le misure: riprova."
        )
    return text


def explain(media: dict, profile: dict, tx: Translate) -> dict:
    """Scrive la spiegazione. Solleva LlmUnavailable o ExplainError."""
    fact_lines = facts(media, profile, tx)
    return {
        "text": _written(fact_lines, prompt(fact_lines)),
        "profile_id": profile["id"],
        "input_key": input_key(media, profile),
        "created_at": datetime.now(UTC).isoformat(),
    }


# Una banda conta come cambiata da mezzo dB in su, come nel grafico.
BAND_CHANGE_DB = 0.5


def compare_facts(cmp: dict, tx: Translate) -> str | None:
    """Le differenze misurate tra due versioni; None se non ce n'e' nessuna."""
    a, b = cmp["a"], cmp["b"]
    lines = [f"Versione A: v{a['version']}", f"Versione B: v{b['version']}"]
    measured = 0
    for row in cmp["rows"]:
        if row["delta"] is None:
            continue
        measured += 1
        digits, unit = row["digits"], row["unit"]
        lines.append(
            f"{tx({'key': row['label'], 'params': {}})}: "
            f"A {_fmt(row['a'], digits, unit)}, B {_fmt(row['b'], digits, unit)}, "
            f"B meno A {row['delta']:+.{digits}f} {unit}".rstrip()
        )
    overs_a, overs_b = (
        (cmp.get("overs") or {}).get("a"),
        (cmp.get("overs") or {}).get("b"),
    )
    if overs_a and overs_b:
        lines.append(
            f"Momenti sopra {overs_b['ceiling']:.1f} dBTP: "
            f"A {overs_a['count']}, B {overs_b['count']}"
        )
    bands = [
        f"{tx({'key': band['name'], 'params': {}})} {band['delta']:+.1f} dB"
        for band in cmp.get("bands") or []
        if abs(band["delta"]) >= BAND_CHANGE_DB
    ]
    if bands:
        lines.append("Energia per banda, B meno A: " + "; ".join(bands))
    elif cmp.get("bands"):
        lines.append("Energia per banda: nessuna banda cambia di mezzo dB o piu'.")
    listening = cmp.get("listening") or {}
    if listening.get("lowered"):
        side = listening["lowered"]
        gain = abs(listening[f"{side}_db"])
        other = "B" if side == "a" else "A"
        lines.append(
            f"Nell'ascolto A/B il lettore abbassa la versione {side.upper()} di "
            f"{gain:.1f} dB e lascia la {other} com'e': cosi' suonano allo stesso "
            "volume. Non serve alzare nessuna delle due."
        )
    return "\n".join(lines) if measured else None


def compare_prompt(fact_lines: str) -> str:
    return (
        "Sei un tecnico del suono. Un musicista confronta due versioni del suo "
        "master, A e B. Spiegagli a parole cosa cambia da A a B e cosa ascoltare "
        "per sentirlo. Scrivi in italiano semplice, da musicista a musicista.\n"
        "Regole:\n"
        f"{_PLAIN_LANGUAGE}"
        "- Usa solo i dati qui sotto. Se citi un numero, scrivilo come e' scritto "
        "qui. Non aggiungere misure, stime o valori nuovi.\n"
        "- Non dire quale versione e' migliore e non consigliarne una: dipende "
        "dall'ascolto e dal gusto. Piu' forte non vuol dire migliore.\n"
        "- Non dire quale strumento cambia: dal master stereo non si puo' sapere.\n"
        "- Non proporre correzioni.\n"
        "- Chiudi ricordando di ascoltarle allo stesso volume e che la scelta e' "
        "del musicista.\n"
        f"- Al massimo {MAX_WORDS - 30} parole, due o tre paragrafi brevi, niente "
        "elenchi e niente titoli.\n\n"
        f"Dati:\n{fact_lines}\n"
    )


def explain_comparison(cmp: dict, tx: Translate) -> dict:
    """Racconta le differenze tra due versioni. Solleva LlmUnavailable o ExplainError."""
    fact_lines = compare_facts(cmp, tx)
    if fact_lines is None:
        raise ExplainError("Le due versioni non hanno misure da confrontare.")
    return {
        "text": _written(fact_lines, compare_prompt(fact_lines)),
        "created_at": datetime.now(UTC).isoformat(),
    }
