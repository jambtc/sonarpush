"""SIP-0104 fasi 7 e 8: stato di validazione e spiegazione a parole."""

import logging

import pytest
from sqlalchemy import select

from app.agents.llm import LlmUnavailable
from app.config import get_settings
from app.models import AuditEvent
from app.services import (
    delivery_checks,
    master_explain,
    master_metrics,
    master_validation,
    mastering_profiles,
)
from tests.conftest import _csrf_from
from tests.test_master_metrics_0104 import METRICS, _page_master

STREAMING = mastering_profiles.resolve(None)
GOOD_FORMAT = {
    "lossless": {"status": "eleggibile", "sample_rate": 48000, "bit_depth": 24}
}


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


def clean(**overrides):
    metrics = {
        "loudness": {"integrated_lufs": -14.0},
        "true_peak_dbtp": -1.5,
        "clipping": {"runs": 0},
        "over_full_scale": 0,
    }
    metrics.update(overrides)
    return metrics


def advice(severity, code="x"):
    return {"severity": severity, "code": code}


def state(media=GOOD_FORMAT, metrics=None, measure=None, items=()):
    result = master_validation.assess(
        media, metrics if metrics is not None else clean(), measure, list(items), "Pop"
    )
    return result["state"]


def test_a_clean_master_is_ready():
    assert state() == master_validation.READY


@pytest.mark.parametrize(
    "rate,bits", [(44100, 24), (48000, 16), (96000, 24), (48000, 32)]
)
def test_lossless_minimum_does_not_imply_delivery_standard(rate, bits):
    media = {"lossless": {"status": "eleggibile", "sample_rate": rate, "bit_depth": bits}}
    assert state(media) == "issue"


@pytest.mark.parametrize("level", [-15.01, -9.0])
def test_loudness_outside_tolerance_needs_review_without_blocking_delivery(level):
    result = master_validation.assess(
        GOOD_FORMAT, clean(), {"integrated_lufs": level}, [], "Pop"
    )
    assert not result["validated"]
    assert result["label"] == "Needs correction"
    row = delivery_checks.rows({"tracks": [], "release": {}}, [], result)[1]
    assert row["state"] == "check" and not row["missing"]


def test_loudness_limits_and_missing_measurement():
    for level in (-15.0, -13.0):
        assert state(metrics=clean(loudness={"integrated_lufs": level})) == "ready"
    assert state(metrics=clean(loudness={"integrated_lufs": -9.0})) == "fix"
    result = master_validation.assess(GOOD_FORMAT, clean(loudness={}), None, [], "Pop")
    assert not result["validated"]


def test_profile_gaps_are_only_notes():
    assert state(items=[advice("observation", "louder_than_profile")]) == "notes"


def test_recommended_advice_means_correction_recommended():
    assert state(items=[advice("recommended")]) == "fix"


@pytest.mark.parametrize(
    ("media", "metrics"),
    [
        (GOOD_FORMAT, clean(clipping={"runs": 2})),
        (GOOD_FORMAT, clean(over_full_scale=5)),
        (GOOD_FORMAT, clean(true_peak_dbtp=0.3)),
        ({"lossless": {"status": "non_eleggibile"}}, clean()),
    ],
)
def test_a_failed_requirement_is_a_relevant_problem(media, metrics):
    assert state(media=media, metrics=metrics) == "issue"


def test_unknown_format_is_not_measured_and_does_not_fail():
    result = master_validation.assess(
        {"lossless": {"status": "da_verificare"}}, clean(), None, [], "Pop"
    )
    fmt = result["levels"]["mandatory"][0]
    assert fmt["key"] == "format" and fmt["ok"] is None
    assert result["state"] == "ready"
    assert not result["validated"]
    assert result["label"] == "Incomplete measurements"


def test_validation_requires_complete_measurements():
    partial = master_validation.assess(GOOD_FORMAT, None, clean(), [], "Pop")
    assert partial["validated"] is False
    rows = delivery_checks.rows({"tracks": [], "release": {}}, [], partial)
    assert rows[1]["state"] == "check" and not rows[1]["missing"]
    full = master_validation.assess(GOOD_FORMAT, clean(), None, [], "Pop")
    assert full["validated"] and full["label"] == "Validated"


def test_no_measures_no_state():
    assert master_validation.assess(GOOD_FORMAT, None, None, [], "Pop") is None


def test_the_state_joins_the_delivery_checklist_without_blocking():
    validation = {"tracks": [], "release": {}}
    plain = delivery_checks.rows(validation, [])
    assert "master_check" not in [row["key"] for row in plain]
    for given, expected in (
        ("ready", "ready"),
        ("notes", "ready"),
        ("fix", "check"),
        ("issue", "unfit"),
    ):
        rows = delivery_checks.rows(
            validation, [], {"state": given, "label": master_validation.LABELS[given]}
        )
        assert rows[1]["key"] == "master_check" and rows[1]["state"] == expected
        # Nessun elemento "mancante": il pacchetto non lo aspetta.
        assert rows[1]["missing"] == []


def media_payload():
    return {
        "version": 3,
        "loudness": {"integrated_lufs": -15.05, "lra_lu": 4.9, "true_peak_dbtp": 0.71},
        "metrics": {**METRICS, "bands": []},
        "validation": {"label": "Correction recommended"},
        "advice": [
            {
                "title": {"key": "Peaks spread over the track", "params": {}},
                "action": {"key": "Apply {gain} dB", "params": {"gain": "-1.9"}},
            }
        ],
    }


def tx(text):
    return text["key"].format(**text.get("params", {}))


def test_facts_hold_only_measured_values_and_computed_advice():
    facts = master_explain.facts(media_payload(), STREAMING, tx)
    assert "Loudness integrato: -15.1 LUFS" in facts
    assert "True peak: 0.25 dBTP" in facts
    assert "Apply -1.9 dB" in facts
    assert "Profilo scelto: Generic streaming, da -15 a -13 LUFS" in facts


def test_values_not_among_the_measures_are_caught():
    facts = master_explain.facts(media_payload(), STREAMING, tx)
    good = "Il true peak e' a 0,25 dBTP: abbassa di 1,9 dB, cosi' resti sotto -1.0 dBTP."
    assert master_explain.invented_values(good, facts) == []
    bad = "Hai un buco di 7,3 dB sui medi e un picco a −2,4 dBTP."
    assert master_explain.invented_values(bad, facts) == ["7,3", "−2,4"]


def test_explain_refuses_an_answer_with_invented_numbers(monkeypatch):
    monkeypatch.setattr(master_explain, "generate", lambda prompt: "Picco a -3.7 dBTP.")
    with pytest.raises(master_explain.ExplainError):
        master_explain.explain(media_payload(), STREAMING, tx)
    monkeypatch.setattr(master_explain, "generate", lambda prompt: "   ")
    with pytest.raises(master_explain.ExplainError):
        master_explain.explain(media_payload(), STREAMING, tx)


def test_the_prompt_forbids_instruments_and_new_corrections(monkeypatch):
    seen = {}

    def fake(prompt):
        seen["prompt"] = prompt
        return "Il master e' quasi pronto. La scelta finale e' tua."

    monkeypatch.setattr(master_explain, "generate", fake)
    result = master_explain.explain(media_payload(), STREAMING, tx)
    assert result["profile_id"] == "streaming" and result["text"].startswith("Il master")
    assert "Non dire quale strumento" in seen["prompt"]
    assert "Non proporre correzioni diverse" in seen["prompt"]
    assert "primo consiglio" in seen["prompt"]
    assert "al primo uso" in seen["prompt"]


def _measured(db_session, user, archive_env, monkeypatch):
    track, master = _page_master(db_session, user, archive_env, monkeypatch)
    db_session.add(master_metrics.analysis_row(master, METRICS))
    db_session.commit()
    return track, master


def _post(client, media_id):
    token = _csrf_from(client.get("/").text)
    return client.post(
        f"/api/catalog/media/{media_id}/explanation",
        json={},
        headers={"X-CSRF-Token": token},
    )


def test_page_shows_the_state_with_its_three_levels(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, _ = _measured(db_session, user, archive_env, monkeypatch)
    page = logged_client.get(f"/brani/{track.id}").text
    panel = page.split("validation-panel", 1)[1].split("</section>", 1)[0]
    # METRICS ha 3 punti di clipping: e' un problema del file.
    assert 'data-validation="issue"' in page
    assert "Da correggere" in panel
    assert "Puoi comunque consegnare" in panel
    assert "Requisiti del file" in panel and "Riferimento delle piattaforme" in panel
    assert "Il tuo profilo" in panel and "Nessun clipping" in panel
    assert "lo decidi tu" in panel
    assert "Spiegamelo in parole semplici" in panel


def test_explanation_endpoint_stores_and_shows_the_text(
    logged_client, db_session, user, archive_env, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger="sonarpush.audit")
    track, master = _measured(db_session, user, archive_env, monkeypatch)
    monkeypatch.setattr(
        master_explain,
        "generate",
        lambda prompt: "Ci sono 3 punti di clipping. Decidi tu.",
    )
    response = _post(logged_client, master.id)
    assert response.status_code == 200, response.text
    assert response.json()["text"].startswith("Ci sono 3 punti")
    row = master_metrics.analysis_for(db_session, master)
    db_session.refresh(row)
    assert row.explanation["profile_id"] == "streaming"
    # Routine event: it goes to the application log, not to the audit table.
    assert (
        db_session.scalar(
            select(AuditEvent).where(AuditEvent.kind == "master.explanation")
        )
        is None
    )
    assert f"kind=master.explanation subject=media:{master.id}" in caplog.text
    page = logged_client.get(f"/brani/{track.id}").text
    assert "Ci sono 3 punti di clipping. Decidi tu." in page
    assert "Spiega di nuovo" in page


def test_explanation_endpoint_refusals(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, master = _page_master(db_session, user, archive_env, monkeypatch)
    # Senza misure dettagliate non c'e' niente da spiegare.
    assert _post(logged_client, master.id).status_code == 409
    db_session.add(master_metrics.analysis_row(master, METRICS))
    db_session.commit()

    def down(prompt):
        raise LlmUnavailable("off")

    monkeypatch.setattr(master_explain, "generate", down)
    assert _post(logged_client, master.id).status_code == 503
    monkeypatch.setattr(get_settings(), "sp_llm_enabled", False)
    assert _post(logged_client, master.id).status_code == 409
    assert "Spiegamelo" not in logged_client.get(f"/brani/{track.id}").text
    no_csrf = logged_client.post(f"/api/catalog/media/{master.id}/explanation", json={})
    assert no_csrf.status_code in (400, 403)
