"""Raccomandazioni deterministiche sul master (SIP-0104, fase 3).

Regole fisse sopra le misure: nessuna IA, nessun valore inventato. Ogni
raccomandazione dice il problema, quanto vale, quanto dovrebbe valere, cosa
fare e cosa aspettarsi. Le stime sono dichiarate come tali e vanno verificate
con una nuova analisi.

I testi sono chiavi inglesi con segnaposto: la pagina li traduce.
"""

from __future__ import annotations

import math

RELEVANT, RECOMMENDED, OBSERVATION = "relevant", "recommended", "observation"
ORDER = {RELEVANT: 0, RECOMMENDED: 1, OBSERVATION: 2}

# Margine sotto il tetto: l'editor lavora al decimo di dB e la nuova misura
# puo' scostarsi di qualche centesimo.
MARGIN_DB = 0.1
# Due blocchi da 100 ms oltre il tetto, separati da meno di questo, sono lo
# stesso istante.
EVENT_GAP_BLOCKS = 3
# Picchi isolati: pochi in assoluto, o rari nel tempo. Oltre, e' il livello
# del brano e si interviene sul guadagno.
ISOLATED_MAX_EVENTS = 3
ISOLATED_PER_MINUTE = 1.0
# Sotto -60 dBFS un DC offset non si sente e non toglie margine.
DC_LIMIT_DBFS = -60.0
MONO_LOSS_DB = -4.0
BALANCE_DB = 1.5
MAX_LISTED_TIMES = 5


def _t(key: str, **params) -> dict:
    return {"key": key, "params": params}


def _db(value: float) -> str:
    return f"{value:+.1f}" if value else "0.0"


def _down(value: float) -> float:
    """Arrotonda al decimo verso il basso: il guadagno piu' prudente."""
    return math.floor(value * 10 + 1e-9) / 10


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def _events(
    blocks: list[float], ceiling: float, step: float
) -> list[tuple[float, float]]:
    """Istanti oltre il tetto: (inizio in secondi, picco in dBTP)."""
    events: list[tuple[float, float]] = []
    last = -EVENT_GAP_BLOCKS - 1
    for index, value in enumerate(blocks):
        if value <= ceiling:
            continue
        if index - last > EVENT_GAP_BLOCKS:
            events.append((index * step, value))
        else:
            start, peak = events[-1]
            events[-1] = (start, max(peak, value))
        last = index
    return events


def overs(metrics: dict | None, ceiling: float) -> dict | None:
    """Quante volte e fra quando il true peak passa il tetto (fase 6)."""
    if not metrics:
        return None
    blocks = metrics.get("true_peak_blocks") or {}
    events = _events(blocks.get("dbtp", []), ceiling, blocks.get("seconds", 0.1))
    return {
        "ceiling": ceiling,
        "count": len(events),
        "first": _clock(events[0][0]) if events else None,
        "last": _clock(events[-1][0]) if events else None,
    }


def _item(severity: str, code: str, title: dict, **fields) -> dict:
    return {
        "severity": severity,
        "code": code,
        "title": title,
        "description": fields.get("description"),
        "causes": fields.get("causes", []),
        "measured": fields.get("measured"),
        "desired": fields.get("desired"),
        "action": fields.get("action"),
        "parameters": fields.get("parameters", {}),
        "expected": fields.get("expected"),
        "contraindications": fields.get("contraindications", []),
    }


# Una banda che si stacca cosi' dalle due vicine e' una misura certa; il
# perche' (risonanza, accumulo, strumento) e' un'ipotesi da ascoltare.
BAND_STEP_DB = 6.0
# Sopra i 12 kHz un calo e' normale per molti strumenti, e per brani generati
# o separati in stem: non si segnala.
BAND_DIP_MAX_HZ = 12000
BAND_HINTS = {
    "build_up": "Often the mid-low build-up that makes a mix muddy.",
    "attack": "Often attacks that can sound harsh.",
}


def _band_notes(bands: list[dict]) -> list[dict]:
    """Bande che si staccano dalle vicine: misura, poi ipotesi da ascoltare.

    Le bande agli estremi non hanno due vicine e non si valutano.
    """
    notes = []
    for before, band, after in zip(bands, bands[1:], bands[2:], strict=False):
        levels = (before["level_db"], band["level_db"], after["level_db"])
        if None in levels:
            continue
        above = band["level_db"] - max(levels[0], levels[2])
        below = min(levels[0], levels[2]) - band["level_db"]
        span = f"{band['low_hz']}–{band['high_hz']} Hz"
        if above >= BAND_STEP_DB:
            delta, code, title = above, "band_peak", "More energy at {span}"
            text = "Measured: {delta} dB above both neighbouring bands."
        elif below >= BAND_STEP_DB and band["high_hz"] <= BAND_DIP_MAX_HZ:
            delta, code, title = below, "band_dip", "Less energy at {span}"
            text = "Measured: {delta} dB below both neighbouring bands."
        else:
            continue
        notes.append(
            _item(
                OBSERVATION,
                code,
                _t(title, span=span),
                description=_t(text, delta=f"{delta:.1f}"),
                causes=[_t(BAND_HINTS[band["key"]])] if band["key"] in BAND_HINTS else [],
                action=_t(
                    "A hypothesis, not a fault: listen to this range in the mix "
                    "project before touching the EQ."
                ),
            )
        )
    return notes


def advise(metrics: dict | None, loudness: dict | None, profile: dict) -> list[dict]:
    """Le raccomandazioni per una versione, dalla piu' grave."""
    if not metrics:
        return []
    items: list[dict] = []
    ceiling = profile["true_peak_ceiling"]
    target = round(ceiling - MARGIN_DB, 2)
    true_peak = metrics["true_peak_dbtp"]
    integrated = (
        loudness["integrated_lufs"]
        if loudness
        else metrics["loudness"].get("integrated_lufs")
    )
    duration = max(metrics["duration_seconds"], 1.0)
    clipping = metrics["clipping"]

    if clipping["runs"]:
        items.append(
            _item(
                RELEVANT,
                "clipping",
                _t("Clipping in the file"),
                description=_t(
                    "{count} points where the wave is cut at full scale, "
                    "the first at {time}.",
                    count=clipping["runs"],
                    time=_clock(clipping["first_seconds"][0]),
                ),
                causes=[
                    _t("The master went over 0 dBFS before the export."),
                    _t("No limiter at the end of the chain, or one set above 0 dB."),
                ],
                measured=_t("{count} points", count=clipping["runs"]),
                desired=_t("No clipping"),
                action=_t(
                    "Export again from the mastering project, with a limiter as the "
                    "last effect."
                ),
                contraindications=[
                    _t(
                        "Lowering the volume of this file does not remove the clipping: "
                        "the cut wave stays cut."
                    )
                ],
            )
        )

    if metrics["over_full_scale"]:
        gain = _down(-MARGIN_DB - metrics["sample_peak_dbfs"])
        items.append(
            _item(
                RECOMMENDED,
                "over_full_scale",
                _t("Over full scale in a floating-point file"),
                description=_t(
                    "{count} samples above 0 dBFS. The file keeps them, but they are "
                    "cut when it becomes a 24-bit master.",
                    count=metrics["over_full_scale"],
                ),
                measured=_t("{value} dBFS", value=_db(metrics["sample_peak_dbfs"])),
                desired=_t("Below {value} dBFS", value=_db(-MARGIN_DB)),
                action=_t(
                    "Apply {gain} dB of gain before exporting the 24-bit master.",
                    gain=_db(gain),
                ),
                parameters={"gain_db": gain},
            )
        )

    blocks = metrics.get("true_peak_blocks") or {}
    events = _events(blocks.get("dbtp", []), ceiling, blocks.get("seconds", 0.1))
    peak_fix = None
    if true_peak > ceiling:
        per_minute = len(events) / (duration / 60)
        isolated = events and (
            len(events) <= ISOLATED_MAX_EVENTS or per_minute <= ISOLATED_PER_MINUTE
        )
        # Sopra 0 dBTP la conversione in formato compresso distorce: non e' piu'
        # una preferenza.
        severity = RELEVANT if true_peak > 0 else RECOMMENDED
        measured = _t("{value} dBTP", value=_db(true_peak))
        desired = _t("At most {value} dBTP", value=_db(ceiling))
        if isolated:
            times = ", ".join(_clock(start) for start, _ in events[:MAX_LISTED_TIMES])
            peak_fix = _item(
                severity,
                "peaks_isolated",
                _t("Isolated peaks over the ceiling"),
                description=_t(
                    "{count} moments over {ceiling} dBTP, at {times}.",
                    count=len(events),
                    ceiling=_db(ceiling),
                    times=times,
                ),
                causes=[_t("Single hits: drums, attacks, a louder note.")],
                measured=measured,
                desired=desired,
                action=_t(
                    "A true peak limiter on the master, ceiling {target} dBTP. The "
                    "rest of the track does not change.",
                    target=_db(target),
                ),
                parameters={"ceiling_dbtp": target},
                expected={"true_peak_dbtp": target, "integrated_lufs": integrated},
                contraindications=[
                    _t(
                        "If the limiter reads sample peaks and not true peak, set it "
                        "0.5 dB lower."
                    )
                ],
            )
        else:
            gain = _down(target - true_peak)
            after = round(integrated + gain, 2) if integrated is not None else None
            contraindications = []
            if after is not None and after < profile["loudness_min"]:
                contraindications.append(
                    _t(
                        "The loudness goes to about {lufs} LUFS, under the profile "
                        "({low}). To keep the level, a true peak limiter can do it "
                        "instead, but it squeezes the peaks: listen before choosing.",
                        lufs=f"{after:.1f}",
                        low=f"{profile['loudness_min']:.0f}",
                    )
                )
            first = events[0][0] if events else 0.0
            last = events[-1][0] if events else duration
            peak_fix = _item(
                severity,
                "peaks_spread",
                _t("Peaks over the ceiling across the track"),
                description=_t(
                    "{count} moments over {ceiling} dBTP, from {first} to {last}: it "
                    "is the level of the whole track.",
                    count=len(events),
                    ceiling=_db(ceiling),
                    first=_clock(first),
                    last=_clock(last),
                ),
                causes=[_t("The master level is too high for this ceiling.")],
                measured=measured,
                desired=desired,
                action=_t(
                    "Apply {gain} dB to the whole master with Amplify. No "
                    "compression needed.",
                    gain=_db(gain),
                ),
                parameters={"gain_db": gain},
                expected={
                    "true_peak_dbtp": round(true_peak + gain, 2),
                    "integrated_lufs": after,
                },
                contraindications=contraindications,
            )
        items.append(peak_fix)

    if integrated is not None and not (peak_fix and peak_fix["code"] == "peaks_spread"):
        if integrated > profile["loudness_max"]:
            gain = _down(profile["loudness_max"] - integrated)
            items.append(
                _item(
                    RECOMMENDED,
                    "louder_than_profile",
                    _t("Louder than the profile"),
                    measured=_t("{value} LUFS", value=f"{integrated:.1f}"),
                    desired=_t(
                        "{low} to {high} LUFS",
                        low=f"{profile['loudness_min']:.0f}",
                        high=f"{profile['loudness_max']:.0f}",
                    ),
                    action=_t(
                        "Apply {gain} dB to the whole master with Amplify.",
                        gain=_db(gain),
                    ),
                    parameters={"gain_db": gain},
                    expected={
                        "true_peak_dbtp": round(true_peak + gain, 2),
                        "integrated_lufs": round(integrated + gain, 2),
                    },
                )
            )
        elif integrated < profile["loudness_min"]:
            gain = math.ceil((profile["loudness_min"] - integrated) * 10 - 1e-9) / 10
            peak_after = round(true_peak + gain, 2)
            fits = peak_after <= target
            items.append(
                _item(
                    OBSERVATION,
                    "quieter_than_profile",
                    _t("Quieter than the profile"),
                    measured=_t("{value} LUFS", value=f"{integrated:.1f}"),
                    desired=_t(
                        "{low} to {high} LUFS",
                        low=f"{profile['loudness_min']:.0f}",
                        high=f"{profile['loudness_max']:.0f}",
                    ),
                    action=_t(
                        "If you want it louder: apply {gain} dB with Amplify.",
                        gain=_db(gain),
                    )
                    if fits
                    else _t(
                        "Raising it by {gain} dB would take the true peak to {peak} "
                        "dBTP: it needs a limiter, which squeezes the peaks. If the "
                        "track sounds right, leave it.",
                        gain=_db(gain),
                        peak=_db(peak_after),
                    ),
                    parameters={"gain_db": gain} if fits else {},
                    expected={
                        "true_peak_dbtp": peak_after,
                        "integrated_lufs": round(integrated + gain, 2),
                    }
                    if fits
                    else None,
                )
            )

    worst_dc = max(c["dc_offset_dbfs"] for c in metrics["channels_detail"])
    if worst_dc > DC_LIMIT_DBFS:
        items.append(
            _item(
                OBSERVATION,
                "dc_offset",
                _t("DC offset"),
                description=_t(
                    "The wave is shifted off zero. It is not heard, but it takes "
                    "headroom."
                ),
                measured=_t("{value} dBFS", value=f"{worst_dc:.1f}"),
                desired=_t("Below {value} dBFS", value=f"{DC_LIMIT_DBFS:.0f}"),
                action=_t("Remove the DC offset on the master."),
            )
        )

    stereo = metrics.get("stereo")
    if stereo:
        correlation = stereo.get("correlation")
        mono = stereo.get("mono_change_db")
        if correlation is not None and correlation < 0:
            items.append(
                _item(
                    RELEVANT,
                    "phase",
                    _t("Channels out of phase"),
                    description=_t(
                        "Left and right cancel each other: in mono, on a phone "
                        "speaker or a smart speaker, part of the music disappears."
                    ),
                    causes=[
                        _t("A channel inverted in the mix."),
                        _t("A stereo widener pushed too far."),
                    ],
                    measured=_t("Correlation {value}", value=f"{correlation:.2f}"),
                    desired=_t("Above 0"),
                    action=_t("Check polarity and stereo effects in the mix project."),
                )
            )
        elif mono is not None and mono < MONO_LOSS_DB:
            items.append(
                _item(
                    RECOMMENDED,
                    "mono",
                    _t("Weak in mono"),
                    description=_t(
                        "Summed to mono the track loses {value} dB: some parts get "
                        "thinner on mono speakers.",
                        value=f"{abs(mono):.1f}",
                    ),
                    measured=_t("{value} dB", value=f"{mono:.1f}"),
                    desired=_t("Above {value} dB", value=f"{MONO_LOSS_DB:.0f}"),
                    action=_t(
                        "Listen in mono and check wide stereo effects in the mix "
                        "project."
                    ),
                )
            )
        balance = stereo.get("balance_db")
        if balance is not None and abs(balance) >= BALANCE_DB:
            items.append(
                _item(
                    OBSERVATION,
                    "balance",
                    _t("One side louder"),
                    measured=_t(
                        "Left +{db} dB" if balance > 0 else "Right +{db} dB",
                        db=f"{abs(balance):.1f}",
                    ),
                    desired=_t("Within {value} dB", value=f"{BALANCE_DB:.1f}"),
                    action=_t(
                        "If it is not a choice, check the panning in the mix project."
                    ),
                )
            )

    items.extend(_band_notes(metrics.get("bands") or []))

    lra = loudness.get("lra_lu") if loudness else metrics["loudness"].get("lra_lu")
    if (
        profile.get("lra_min") is not None
        and lra is not None
        and lra < profile["lra_min"]
    ):
        items.append(
            _item(
                OBSERVATION,
                "narrow_dynamics",
                _t("Narrow dynamics for the profile"),
                description=_t(
                    "Only a reference: listen whether the quiet and loud parts "
                    "still breathe. No change needed if it sounds right."
                ),
                measured=_t("LRA {value} LU", value=f"{lra:.1f}"),
                desired=_t("From {value} LU", value=f"{profile['lra_min']:.0f}"),
            )
        )

    items.sort(key=lambda item: ORDER[item["severity"]])
    return items
