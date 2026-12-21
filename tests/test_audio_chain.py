"""Stato della catena audio: carica -> analizza -> masterizza (SIP-0078).

Lo stato e' una funzione pura delle righe che la scheda ha gia': qui si verifica
contro dati costruiti a mano, senza database e senza file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import audio_chain

PROFILE = {"target_lufs": -14.0, "true_peak_ceiling_dbtp": -1.0}


def _loudness(integrated: float, peak: float, status: str, peak_status: str) -> dict:
    return {
        "target_lufs": -14.0,
        "true_peak_ceiling_dbtp": -1.0,
        "integrated_lufs": integrated,
        "true_peak_dbtp": peak,
        "lra_lu": 5.5,
        "loudness_status": status,
        "peak_status": peak_status,
    }


def _master(
    media_id: int,
    version: int,
    *,
    selected: bool = False,
    source: int | None = None,
    loudness: dict | None = None,
    available: bool = True,
    filename: str = "mix.wav",
) -> dict:
    return {
        "id": media_id,
        "role": "master",
        "version": version,
        "filename": filename,
        "available": available,
        "selected_master": selected,
        "source_media_id": source,
        "loudness": loudness,
    }


def _job(kind: str, state: str, media_id: int | None) -> dict:
    return {"kind": kind, "state": state, "source_media_id": media_id}


def _by_key(result: dict) -> dict:
    return {step["key"]: step for step in result["steps"]}


def test_without_a_loudness_profile_there_is_no_sequence():
    """Senza bersaglio la normalizzazione non si offre: ne' la sequenza."""
    assert audio_chain.state([_master(1, 1, selected=True)], [], None) is None
    assert audio_chain.state([], [], {}) is None


def test_empty_archive_asks_for_the_file_and_blocks_the_rest():
    steps = _by_key(audio_chain.state([], [], PROFILE))
    assert steps["upload"]["state"] == "todo"
    # I passi successivi non sono "da fare": non sono raggiungibili, e dicono
    # perche'. Era il punto della segnalazione: otto sezioni sempre cliccabili.
    assert steps["analysis"]["state"] == "blocked"
    assert steps["master"]["state"] == "blocked"
    assert "master" in steps["analysis"]["message"]


def test_an_uploaded_file_is_already_active():
    """Un file caricato dall'autore e' attivo subito: il passo uno e' fatto."""
    result = audio_chain.state(
        [_master(1, 1, selected=True, filename="take3.wav")], [], PROFILE
    )
    steps = _by_key(result)
    assert steps["upload"]["state"] == "done"
    assert steps["upload"]["params"] == {"version": "v1", "filename": "take3.wav"}
    assert result["current"] == "analysis"


def test_masters_without_an_active_one_ask_to_activate_not_to_upload():
    steps = _by_key(audio_chain.state([_master(1, 1)], [], PROFILE))
    assert steps["upload"]["state"] == "todo"
    assert "activate" in steps["upload"]["message"]


def test_a_running_measurement_is_in_progress_not_a_task():
    """Durante la misura non c'e' niente da fare: va detto, non chiesto."""
    media = [_master(1, 1, selected=True)]
    jobs = [_job("loudness", "running", 1)]
    steps = _by_key(audio_chain.state(media, jobs, PROFILE))
    assert steps["analysis"]["state"] == "running"
    assert steps["master"]["state"] == "blocked"


def test_a_job_without_a_source_still_counts_as_running():
    """Dichiarare "niente in corso" mentre qualcosa gira e' il peggiore errore."""
    media = [_master(1, 1, selected=True)]
    steps = _by_key(audio_chain.state(media, [_job("loudness", "queued", None)], PROFILE))
    assert steps["analysis"]["state"] == "running"


def test_a_master_on_target_closes_the_chain():
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-14.1, -1.8, "in_linea", "entro_soglia"),
        )
    ]
    result = audio_chain.state(media, [], PROFILE)
    steps = _by_key(result)
    assert steps["analysis"]["state"] == "done"
    assert steps["master"]["state"] == "done"
    # Nessun passo aperto: i materiali derivati possono partire.
    assert result["current"] is None


def test_room_under_the_ceiling_offers_a_constant_gain():
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
        )
    ]
    step = _by_key(audio_chain.state(media, [], PROFILE))["master"]
    assert step["state"] == "todo"
    assert step["params"] == {"gain": "+4.0"}
    assert "volume only" in step["message"]
    assert not step.get("reexport")


def test_no_room_under_the_ceiling_sends_the_author_back_to_the_editor():
    """Il caso misurato sul brano di prova: +1,1 dB su un picco di +0,28 dBTP.

    La normalizzazione funziona comunque, ma comprime i picchi: il passo deve
    dirlo prima del clic, e mostrare la via d'uscita invece di un vicolo chiuso.
    """
    media = [
        _master(
            7,
            1,
            selected=True,
            loudness=_loudness(-15.13, 0.28, "piu_basso", "oltre_soglia"),
        )
    ]
    step = _by_key(audio_chain.state(media, [], PROFILE))["master"]
    assert step["state"] == "todo"
    assert step["reexport"] is True
    assert step["media_id"] == 7
    assert step["params"] == {"gain": "+1.1", "peak": "+1.4"}
    assert "compresses the peaks" in step["message"]


def test_a_produced_version_waits_for_a_decision():
    """Le versioni prodotte non sono attive di proposito: prima si ascoltano."""
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
        ),
        _master(2, 2, source=1),
    ]
    step = _by_key(audio_chain.state(media, [], PROFILE))["master"]
    assert step["state"] == "todo"
    assert step["params"] == {"version": "v2"}
    # Abbandonarla e' una scelta legittima, e il testo lo dice.
    assert "only takes space" in step["message"]


def test_only_the_leaf_version_is_the_open_decision():
    """v1 -> v2 -> v3: la decisione aperta e' la v3, non la v2 di mezzo."""
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
        ),
        _master(2, 2, source=1),
        _master(3, 3, source=2),
    ]
    step = _by_key(audio_chain.state(media, [], PROFILE))["master"]
    # La v2 e' superata dalla v3, quindi non e' piu' una decisione; la v3 non
    # discende dall'attiva, quindi non e' un candidato di questo passo.
    assert step["params"] == {"gain": "+4.0"}


def test_a_deleted_version_is_not_a_pending_decision():
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
        ),
        _master(2, 2, source=1, available=False),
    ]
    step = _by_key(audio_chain.state(media, [], PROFILE))["master"]
    assert step["params"] == {"gain": "+4.0"}


def test_an_active_produced_version_is_the_final_master():
    """Dopo "Rendi attivo" la catena e' chiusa, non ricomincia."""
    media = [
        _master(1, 1, loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia")),
        _master(
            2,
            2,
            selected=True,
            source=1,
            loudness=_loudness(-14.0, -1.2, "in_linea", "entro_soglia"),
        ),
    ]
    result = audio_chain.state(media, [], PROFILE)
    assert _by_key(result)["master"]["state"] == "done"
    assert result["current"] is None


def test_a_production_in_flight_is_not_a_decision_yet():
    media = [
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
        )
    ]
    steps = _by_key(audio_chain.state(media, [_job("normalize", "running", 1)], PROFILE))
    assert steps["master"]["state"] == "running"


def test_stems_do_not_enter_the_chain():
    """Il profilo di banda e gli stem non sono passi: non devono spostare lo stato."""
    media = [
        {"id": 9, "role": "stem", "available": True, "version": 1},
        _master(
            1,
            1,
            selected=True,
            loudness=_loudness(-14.1, -1.8, "in_linea", "entro_soglia"),
        ),
    ]
    assert audio_chain.state(media, [], PROFILE)["current"] is None


@pytest.mark.parametrize(
    "media,jobs",
    [
        ([], []),
        ([_master(1, 1)], []),
        ([_master(1, 1, selected=True)], []),
        ([_master(1, 1, selected=True)], [_job("loudness", "running", 1)]),
        (
            [
                _master(
                    1,
                    1,
                    selected=True,
                    loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
                )
            ],
            [],
        ),
        (
            [
                _master(
                    1,
                    1,
                    selected=True,
                    loudness=_loudness(-15.13, 0.28, "piu_basso", "oltre_soglia"),
                )
            ],
            [],
        ),
        (
            [
                _master(
                    1,
                    1,
                    selected=True,
                    loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
                ),
                _master(2, 2, source=1),
            ],
            [],
        ),
        (
            [
                _master(
                    1,
                    1,
                    selected=True,
                    loudness=_loudness(-14.1, -1.8, "in_linea", "entro_soglia"),
                )
            ],
            [],
        ),
        (
            [
                _master(
                    1,
                    1,
                    selected=True,
                    loudness=_loudness(-18.0, -6.0, "piu_basso", "entro_soglia"),
                )
            ],
            [_job("normalize", "running", 1)],
        ),
    ],
)
def test_every_message_is_in_the_italian_catalog(media, jobs):
    """Un messaggio senza voce di catalogo resterebbe in inglese in pagina.

    E un segnaposto che i valori non prevedono farebbe cadere il testo sulla
    sorgente inglese: entrambe le cose si vedono solo guardando il catalogo.
    """
    catalog = json.loads((Path("app/locales/it.json")).read_text(encoding="utf-8"))
    for step in audio_chain.state(media, jobs, PROFILE)["steps"]:
        assert step["message"] in catalog, step["message"]
        catalog[step["message"]].format(**step["params"])


def test_explicit_master_choice_closes_chain_even_above_peak_target():
    row = _master(
        1, 1, selected=True,
        loudness=_loudness(-15, 0.2, "piu_basso", "oltre_soglia"),
    )
    row["technical"] = {"confirmed_master_id": 1}
    assert audio_chain.state([row], [], PROFILE)["current"] is None
    row["technical"]["confirmed_master_id"] = 2
    assert audio_chain.state([row], [], PROFILE)["current"] == "master"
