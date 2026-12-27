"""SIP-0104 fasi 2 e 3: profili di mastering e raccomandazioni calcolate."""

import io
import subprocess

import pytest

from app.config import get_settings
from app.models import Track, TrackMedia
from app.services import loudness, master_advice, master_metrics, mastering_profiles
from app.services import track_archive as archive
from tests.conftest import _csrf_from

JAZZ = mastering_profiles.resolve({"id": "jazz_fusion"})
STREAMING = mastering_profiles.resolve(None)


def metrics(**overrides):
    """Misure di un master pulito a -15 LUFS, true peak -2 dBTP, 5 minuti."""
    base = {
        "duration_seconds": 300.0,
        "loudness": {"integrated_lufs": -15.0, "lra_lu": 7.0},
        "true_peak_dbtp": -2.0,
        "sample_peak_dbfs": -2.2,
        "channels_detail": [{"dc_offset_dbfs": -110.0}, {"dc_offset_dbfs": -110.0}],
        "clipping": {"runs": 0, "samples": 0, "first_seconds": []},
        "over_full_scale": 0,
        "stereo": {"correlation": 0.8, "balance_db": 0.2, "mono_change_db": -1.2},
        "true_peak_blocks": {"seconds": 0.1, "dbtp": [-6.0] * 3000},
    }
    base.update(overrides)
    return base


def blocks_with_peaks(times, value, total=3000):
    dbtp = [-6.0] * total
    for seconds in times:
        dbtp[round(seconds * 10)] = value
    return {"seconds": 0.1, "dbtp": dbtp}


def loud(integrated, true_peak, lra=7.0):
    return {"integrated_lufs": integrated, "true_peak_dbtp": true_peak, "lra_lu": lra}


def codes(items):
    return [item["code"] for item in items]


# --- Profili ---------------------------------------------------------------


def test_default_profile_is_generic_streaming():
    assert STREAMING["id"] == "streaming" and STREAMING["chosen"] is False
    assert (STREAMING["loudness_min"], STREAMING["loudness_max"]) == (-15.0, -13.0)


def test_jazz_fusion_reference_values():
    assert (JAZZ["loudness_min"], JAZZ["loudness_max"]) == (-16.0, -14.0)
    assert JAZZ["true_peak_ceiling"] == -1.0 and JAZZ["chosen"] is True


def test_loud_genres_keep_two_db_of_headroom():
    for name in ("pop_rock", "electronic"):
        assert mastering_profiles.resolve({"id": name})["true_peak_ceiling"] == -2.0


def test_custom_profile_is_validated():
    good = {
        "id": "custom",
        "loudness_min": -17,
        "loudness_max": -15,
        "true_peak_ceiling": -1.5,
    }
    assert mastering_profiles.validate(good) == {
        "id": "custom",
        "loudness_min": -17.0,
        "loudness_max": -15.0,
        "true_peak_ceiling": -1.5,
    }
    for bad in (
        {"id": "nope"},
        {
            "id": "custom",
            "loudness_min": -15,
            "loudness_max": -17,
            "true_peak_ceiling": -1,
        },
        {
            "id": "custom",
            "loudness_min": -40,
            "loudness_max": -15,
            "true_peak_ceiling": -1,
        },
        {
            "id": "custom",
            "loudness_min": -17,
            "loudness_max": -15,
            "true_peak_ceiling": 1,
        },
        {"id": "custom", "loudness_min": -17, "loudness_max": -15},
        {
            "id": "custom",
            "loudness_min": "nan",
            "loudness_max": -15,
            "true_peak_ceiling": -1,
        },
    ):
        with pytest.raises(mastering_profiles.ProfileError):
            mastering_profiles.validate(bad)
    # Un valore salvato e poi diventato invalido non rompe la pagina.
    assert mastering_profiles.resolve({"id": "gone"})["id"] == "streaming"


# --- Raccomandazioni -----------------------------------------------------------


def test_the_real_case_spread_peaks_get_a_uniform_gain():
    # liberta-master.wav: -15,05 LUFS, +0,71 dBTP, picchi in tutto il brano.
    times = [9 + i * 7.1 for i in range(39)]
    items = master_advice.advise(
        metrics(true_peak_dbtp=0.71, true_peak_blocks=blocks_with_peaks(times, 0.71)),
        loud(-15.05, 0.71),
        JAZZ,
    )
    fix = items[0]
    assert fix["code"] == "peaks_spread"
    # Sopra 0 dBTP non e' una preferenza: la conversione distorce.
    assert fix["severity"] == "relevant"
    # -1,10 - 0,71 = -1,81, arrotondato verso il prudente: -1,9 dB.
    assert fix["parameters"] == {"gain_db": -1.9}
    assert fix["expected"] == {"true_peak_dbtp": -1.19, "integrated_lufs": -16.95}
    assert fix["description"]["params"]["count"] == 39
    # -16,95 LUFS esce dal profilo Jazz Fusion: la pagina lo dice.
    assert fix["contraindications"][0]["params"]["lufs"] == "-16.9"
    # Niente doppione sul loudness: il guadagno e' gia' nella prima voce.
    assert "quieter_than_profile" not in codes(items)


def test_isolated_peaks_get_a_true_peak_limiter():
    items = master_advice.advise(
        metrics(
            true_peak_dbtp=-0.4, true_peak_blocks=blocks_with_peaks([62.0, 181.5], -0.4)
        ),
        loud(-15.0, -0.4),
        JAZZ,
    )
    fix = items[0]
    assert fix["code"] == "peaks_isolated" and fix["severity"] == "recommended"
    assert fix["parameters"] == {"ceiling_dbtp": -1.1}
    assert fix["description"]["params"]["times"] == "1:02, 3:01"
    assert fix["expected"]["integrated_lufs"] == -15.0


def test_clipping_comes_first_and_says_lowering_does_not_fix_it():
    items = master_advice.advise(
        metrics(clipping={"runs": 4, "samples": 14, "first_seconds": [69.4]}),
        loud(-15.0, -2.0),
        JAZZ,
    )
    assert items[0]["code"] == "clipping" and items[0]["severity"] == "relevant"
    assert items[0]["description"]["params"]["time"] == "1:09"
    assert "does not remove the clipping" in items[0]["contraindications"][0]["key"]


def test_a_clean_master_in_range_needs_nothing():
    assert master_advice.advise(metrics(), loud(-15.0, -2.0), JAZZ) == []
    assert master_advice.advise(None, loud(-15.0, -2.0), JAZZ) == []


def test_louder_than_profile_is_lowered_without_compression():
    items = master_advice.advise(metrics(true_peak_dbtp=-2.5), loud(-9.0, -2.5), JAZZ)
    assert codes(items) == ["louder_than_profile"]
    assert items[0]["parameters"] == {"gain_db": -5.0}
    # Lo stesso master, sotto un profilo Pop, va bene cosi'.
    pop = mastering_profiles.resolve({"id": "pop_rock"})
    assert master_advice.advise(metrics(true_peak_dbtp=-2.5), loud(-9.0, -2.5), pop) == []


def test_quieter_than_profile_never_prescribes_a_limiter():
    room = master_advice.advise(metrics(true_peak_dbtp=-4.0), loud(-17.0, -4.0), JAZZ)
    assert codes(room) == ["quieter_than_profile"]
    assert room[0]["severity"] == "observation"
    assert room[0]["parameters"] == {"gain_db": 1.0}
    tight = master_advice.advise(metrics(true_peak_dbtp=-1.5), loud(-17.0, -1.5), JAZZ)
    assert tight[0]["parameters"] == {} and tight[0]["expected"] is None
    assert "leave it" in tight[0]["action"]["key"]


def test_stereo_dc_and_dynamics_notes():
    items = master_advice.advise(
        metrics(
            channels_detail=[{"dc_offset_dbfs": -45.0}, {"dc_offset_dbfs": -110.0}],
            stereo={"correlation": -0.3, "balance_db": -2.0, "mono_change_db": -9.0},
        ),
        loud(-15.0, -2.0, lra=3.5),
        JAZZ,
    )
    assert codes(items) == ["phase", "dc_offset", "balance", "narrow_dynamics"]
    weak = master_advice.advise(
        metrics(stereo={"correlation": 0.2, "balance_db": 0.0, "mono_change_db": -5.0}),
        loud(-15.0, -2.0),
        STREAMING,
    )
    assert codes(weak) == ["mono"]


def test_float_overs_ask_for_gain_before_the_24_bit_export():
    items = master_advice.advise(
        metrics(over_full_scale=120, sample_peak_dbfs=1.3, true_peak_dbtp=-2.0),
        loud(-15.0, -2.0),
        JAZZ,
    )
    assert codes(items) == ["over_full_scale"]
    assert items[0]["parameters"] == {"gain_db": -1.4}


# --- Pagina e API --------------------------------------------------------------


@pytest.fixture
def page_master(db_session, user, tmp_path, monkeypatch):
    settings = get_settings()
    for name, folder in (
        ("sp_track_archive_path", "archive"),
        ("sp_vault_path", "vault"),
        ("sp_artwork_path", "artwork"),
    ):
        monkeypatch.setattr(settings, name, str(tmp_path / folder))
    wav = tmp_path / "m.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=997:sample_rate=48000:duration=2",
            "-c:a",
            "pcm_s24le",
            str(wav),
        ],
        check=True,
    )
    track = Track(title="Consigli", catalog={"artist": "Duo"})
    db_session.add(track)
    db_session.flush()
    master = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav.read_bytes()), "m.wav"
    )
    db_session.add(
        loudness.analysis_row(
            master,
            loudness.profile(),
            {
                "integrated_lufs": -15.05,
                "true_peak_dbtp": 0.71,
                "lra_lu": 4.9,
                "threshold_lufs": -25.0,
                "target_offset_db": 0.0,
                "loudness_status": "in_linea",
                "peak_status": "oltre_soglia",
                "raw": {},
            },
        )
    )
    times = [9 + i * 7.1 for i in range(39)]
    db_session.add(
        master_metrics.analysis_row(
            master,
            {
                **metrics(
                    true_peak_dbtp=0.71, true_peak_blocks=blocks_with_peaks(times, 0.71)
                ),
                "sample_rate": 48000,
                "channels": 2,
                "rms_dbfs": -17.0,
                "crest_factor_db": 16.8,
                "loudness": {
                    "integrated_lufs": -15.05,
                    "lra_lu": 4.9,
                    "momentary_max_lufs": -10.0,
                    "short_term_max_lufs": -12.0,
                },
            },
        )
    )
    db_session.commit()
    return track


def test_page_shows_what_to_do_first_against_the_chosen_reference(
    logged_client, db_session, page_master
):
    page_master.mastering_profile = {"id": "jazz_fusion"}
    db_session.commit()
    page = logged_client.get(f"/brani/{page_master.id}").text
    block = page.split("data-metrics=", 1)[1].split("</section>", 1)[0]
    assert '<option value="jazz_fusion" selected>Jazz / Jazz Fusion</option>' in block
    assert "Da -16.0 a -14.0 LUFS · tetto -1.0 dBTP" in block
    panel = page.split("data-validation=", 1)[1]
    assert panel.count("data-primary-action") == 1
    assert (
        panel.index("Cosa fare")
        < panel.index("Amplification -1.9 dB")
        < panel.index("Carica la nuova versione e ripeti la verifica.")
        < panel.index("validation-levels")
        < panel.index("studio-graphs")
    )
    block = panel.split("studio-graphs", 1)[0]
    assert 'data-advice="peaks_spread"' in block
    assert "Problema tecnico rilevante" in block
    assert "Applica -1.9 dB a tutto il master con Amplify." in block
    assert "true peak -1.19 dBTP · -16.9 LUFS" in block
    assert "sotto il riferimento (-16)" in block
    # I passi in Audacity: il progetto di mastering, Amplify, la prossima versione.
    assert "In Audacity apri consigli-master.aup4" in block
    assert "Amplification -1.9 dB, Allow clipping disattivato" in block
    assert "Esporta come consigli-master-v2.wav" in block
    assert "Riparti da consigli-premaster.wav" in block


@pytest.mark.parametrize(
    "level, verdict, action",
    [
        (-15.0, "Validato", "Nessuna correzione necessaria"),
        (-15.05, "Da correggere", "Regola il volume"),
    ],
)
def test_observation_is_not_a_required_action(
    logged_client, db_session, page_master, level, verdict, action
):
    master = db_session.query(TrackMedia).filter_by(track_id=page_master.id).one()
    loudness.analysis_for(db_session, master).integrated_lufs = level
    row = master_metrics.analysis_for(db_session, master)
    row.metrics = {
        **row.metrics,
        "true_peak_dbtp": -2.0,
        "true_peak_blocks": blocks_with_peaks([], -2.0),
        "stereo": {**row.metrics["stereo"], "balance_db": 4.0},
    }
    page_master.mastering_profile = {"id": "jazz_fusion"}
    db_session.commit()
    page = logged_client.get(f"/brani/{page_master.id}").text
    assert 'data-advice="balance"' in page
    panel = page.split("validation-panel", 1)[1].split("</section>", 1)[0]
    assert f">{verdict}</span>" in panel
    assert "Advisory only" not in panel and "Esito consultivo" in panel
    assert (
        panel.index("Cosa fare") < panel.index(action) < panel.index("validation-levels")
    )
    assert ("data-primary-action" in panel) == (level < -15.0)


def test_saving_the_profile(logged_client, db_session, page_master):
    headers = {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}
    url = f"/api/catalog/tracks/{page_master.id}/mastering-profile"
    response = logged_client.put(url, json={"id": "classical"}, headers=headers)
    assert response.status_code == 200
    assert response.json()["profile"]["name"] == "Classical"
    db_session.refresh(page_master)
    assert page_master.mastering_profile == {"id": "classical"}
    custom = {
        "id": "custom",
        "loudness_min": -17,
        "loudness_max": -15,
        "true_peak_ceiling": -1.5,
    }
    assert logged_client.put(url, json=custom, headers=headers).status_code == 200
    bad = {**custom, "loudness_min": -12}
    assert logged_client.put(url, json=bad, headers=headers).status_code == 422
    db_session.refresh(page_master)
    assert page_master.mastering_profile["loudness_min"] == -17.0
    # Senza il token CSRF la scelta non passa.
    assert logged_client.put(url, json={"id": "pop_rock"}).status_code in (400, 403)
