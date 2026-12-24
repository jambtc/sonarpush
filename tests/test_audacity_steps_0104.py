"""SIP-0104 fase 4: le raccomandazioni come passi in Audacity 4."""

from app.services import audacity_steps


def item(code, **parameters):
    return {"code": code, "parameters": parameters}


def keys(result):
    return [step["key"] for step in result["steps"]]


def test_file_names_come_from_the_title():
    assert audacity_steps.base_name("Libertà") == "liberta"
    assert audacity_steps.base_name("Corrente in Fa minore") == "corrente-in-fa-minore"
    assert audacity_steps.base_name("——") == "brano"
    assert audacity_steps.files("liberta") == {
        "mix": "liberta-mix.aup4",
        "premaster": "liberta-premaster.wav",
        "master_project": "liberta-master.aup4",
    }


def test_spread_peaks_amplify_the_master_project_and_export_the_next_version():
    result = audacity_steps.steps(item("peaks_spread", gain_db=-1.9), "Libertà", 3, -1.1)
    assert result["file"] == "liberta-master.aup4"
    assert result["steps"][1]["params"] == {"gain": "-1.9"}
    assert "Allow clipping off" in result["steps"][1]["key"]
    assert result["export"]["params"] == {"name": "liberta-master-v3.wav"}
    assert "Signed 24-bit PCM" in result["export"]["key"]
    # Senza progetto si riparte dal premaster, mai dal WAV definitivo.
    assert result["fallback"]["params"] == {"name": "liberta-premaster.wav"}


def test_isolated_peaks_use_the_limiter_with_threshold_equal_to_output():
    result = audacity_steps.steps(
        item("peaks_isolated", ceiling_dbtp=-1.1), "Libertà", 3, -1.1
    )
    limiter = result["steps"][0]
    # Limiter sui campioni: mezzo dB sotto il tetto di true peak.
    assert limiter["params"] == {"level": "-1.6"}
    assert "Threshold {level} dB and Output {level} dB" in limiter["key"]


def test_clipping_uses_the_profile_ceiling():
    result = audacity_steps.steps(item("clipping"), "Libertà", 3, -2.1)
    assert result["steps"][1]["params"] == {"level": "-2.6"}


def test_mix_problems_go_back_to_the_mix_project_through_the_premaster():
    result = audacity_steps.steps(item("phase"), "Libertà", 3, -1.1)
    assert result["file"] == "liberta-mix.aup4"
    assert result["steps"][1]["params"] == {"name": "liberta-premaster.wav"}
    assert "32-bit float" in result["steps"][1]["key"]
    assert result["steps"][2]["params"] == {"name": "liberta-master.aup4"}


def test_no_steps_when_there_is_nothing_to_do_in_the_editor():
    assert audacity_steps.steps(item("quieter_than_profile"), "X", 2, -1.1) is None
    assert audacity_steps.steps(item("narrow_dynamics"), "X", 2, -1.1) is None
    dc = audacity_steps.steps(item("dc_offset"), "X", 2, -1.1)
    assert "Remove DC offset" in keys(dc)[1]
