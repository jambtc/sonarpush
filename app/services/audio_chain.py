"""Stato della catena audio: carica -> analizza -> masterizza (SIP-0078).

Il tab Audio mostrava otto sezioni tutte raggiungibili sempre e nessuna
diceva a che punto fosse la lavorazione. Le prime tre non sono alternative:
sono una sequenza, e in piu' e' una sequenza che puo' tornare indietro, perche'
quando la normalizzazione comprimerebbe i picchi la via d'uscita e' riesportare
il file dal proprio editor e ricaricarlo.

Qui si calcola solo lo stato, dai dati che la scheda ha gia': le righe dei
media, i lavori in corso e il profilo di loudness. Nessuna query, nessun
accesso ai file: cosi' lo stato e' verificabile a tavolino e la pagina non
duplica le condizioni dei comandi che mostra.

I testi escono in inglese come chiavi di messaggio, con i valori gia'
formattati a parte: la traduzione resta nel catalogo e non qui.
"""

from __future__ import annotations

from typing import Any

# Chiavi dei passi. Sono anche l'ancora della sezione da aprire.
UPLOAD = "upload"
ANALYSIS = "analysis"
MASTER = "master"

SECTIONS = {UPLOAD: "audio-file", ANALYSIS: "audio-file", MASTER: "audio-master"}

# Lavori che producono una versione nuova: finche' uno di questi gira, il passo
# della masterizzazione e' in corso e non c'e' niente da decidere.
PRODUCING_KINDS = ("normalize", "mastering", "eq_master", "remaster_24bit")

RUNNING_STATES = ("queued", "running", "cancel_requested")


def _running(jobs: list[dict], kinds: tuple[str, ...], media_id: int | None) -> bool:
    """Un lavoro in corso fra quelli indicati, sul media indicato.

    `source_media_id` manca su alcuni lavori storici: in quel caso il lavoro
    conta comunque, perche' dichiarare "niente in corso" mentre qualcosa gira
    e' l'errore peggiore dei due.
    """
    return any(
        job.get("kind") in kinds
        and job.get("state") in RUNNING_STATES
        and job.get("source_media_id") in (media_id, None)
        for job in jobs
    )


def _step(key: str, state: str, message: str, **params: str) -> dict[str, Any]:
    return {
        "key": key,
        "state": state,
        "message": message,
        "params": params,
        "section": SECTIONS[key],
    }


def _upload(masters: list[dict], active: dict | None) -> dict[str, Any]:
    if active is not None:
        return _step(
            UPLOAD,
            "done",
            "Version {version} active · {filename}",
            version=f"v{active['version']}",
            filename=str(active.get("filename") or ""),
        )
    if masters:
        # File in archivio ma nessuno attivo: succede dopo aver eliminato la
        # versione attiva. Il passo non e' "da fare" nel senso di caricare.
        return _step(
            UPLOAD,
            "todo",
            "No active version: activate one from the version history.",
        )
    return _step(UPLOAD, "todo", "Export the file from your editor and upload it here.")


def _analysis(active: dict | None, jobs: list[dict]) -> dict[str, Any]:
    if active is None:
        return _step(ANALYSIS, "blocked", "An uploaded master is needed first.")
    measure = active.get("loudness")
    if measure:
        return _step(
            ANALYSIS,
            "done",
            "{integrated} LUFS integrated · true peak {peak} dBTP",
            integrated=f"{measure['integrated_lufs']:.1f}",
            peak=f"{measure['true_peak_dbtp']:+.1f}",
        )
    if _running(jobs, ("loudness",), active["id"]):
        return _step(
            ANALYSIS, "running", "Measuring: the numbers appear as soon as it is ready."
        )
    return _step(ANALYSIS, "todo", "Loudness not measured yet: start the measurement.")


def _candidates(masters: list[dict], active: dict) -> list[dict]:
    """Versioni prodotte dall'attiva e non ancora scelte.

    Solo le foglie: se da una versione prodotta ne e' nata un'altra, quella di
    mezzo non e' piu' la decisione aperta.
    """
    superseded = {
        row.get("source_media_id") for row in masters if row.get("source_media_id")
    }
    return [
        row
        for row in masters
        if row.get("source_media_id") == active["id"]
        and not row.get("selected_master")
        and row["id"] not in superseded
    ]


def _master(
    active: dict | None, masters: list[dict], jobs: list[dict], analysis_state: str
) -> dict[str, Any]:
    if active is None or analysis_state == "blocked":
        return _step(MASTER, "blocked", "An uploaded master is needed first.")
    if analysis_state != "done":
        return _step(MASTER, "blocked", "The analysis has to be ready first.")
    if _running(jobs, PRODUCING_KINDS, active["id"]):
        return _step(MASTER, "running", "Creating a new version: wait for it to finish.")
    if active.get("technical", {}).get("confirmed_master_id") == active["id"]:
        return _step(
            MASTER, "done", "Version {version} confirmed for delivery.",
            version=f"v{active['version']}",
        )
    pending = _candidates(masters, active)
    if pending:
        newest = max(pending, key=lambda row: row["version"])
        return _step(
            MASTER,
            "todo",
            "Listen to version {version} and decide: make it active, or leave it. "
            "An abandoned version only takes space, nothing else.",
            version=f"v{newest['version']}",
        )
    measure = active["loudness"]
    # Le stesse condizioni dei comandi della sezione: se divergono, la barra
    # promette un passo che la pagina non offre.
    on_target = (
        measure["loudness_status"] == "in_linea"
        and measure["peak_status"] != "oltre_soglia"
    )
    if on_target:
        return _step(
            MASTER,
            "done",
            "Master on target: {integrated} LUFS, true peak within the ceiling.",
            integrated=f"{measure['integrated_lufs']:.1f}",
        )
    gain = measure["target_lufs"] - measure["integrated_lufs"]
    peak_after = measure["true_peak_dbtp"] + gain
    if peak_after > measure["true_peak_ceiling_dbtp"]:
        # Qui la sequenza torna indietro, e va detto: normalizzare funziona
        # comunque, ma comprime i picchi invece di alzare tutto allo stesso modo.
        step = _step(
            MASTER,
            "todo",
            "The gain needed ({gain} dB) would take the true peak to {peak} dBTP, "
            "past the ceiling: normalizing here compresses the peaks. "
            "For volume only, export the file again with a lower peak.",
            gain=f"{gain:+.1f}",
            peak=f"{peak_after:+.1f}",
        )
        step["reexport"] = True
        step["media_id"] = active["id"]
        return step
    return _step(
        MASTER,
        "todo",
        "Create a normalized version: a constant {gain} dB, volume only.",
        gain=f"{gain:+.1f}",
    )


def state(
    media: list[dict], jobs: list[dict], loudness_profile: dict | None = None
) -> dict[str, Any] | None:
    """I tre passi della catena, piu' quello a cui tocca adesso.

    Senza profilo di loudness l'analisi non ha un bersaglio e la sezione non
    offre la normalizzazione: in quel caso non si mostra una sequenza che
    non si puo' percorrere.
    """
    if not loudness_profile:
        return None
    masters = [
        row for row in media if row.get("role") == "master" and row.get("available")
    ]
    active = next((row for row in masters if row.get("selected_master")), None)
    upload = _upload(masters, active)
    analysis = _analysis(active, jobs)
    master = _master(active, masters, jobs, analysis["state"])
    steps = [upload, analysis, master]
    current = next(
        (step["key"] for step in steps if step["state"] != "done"),
        None,
    )
    return {"steps": steps, "current": current}
