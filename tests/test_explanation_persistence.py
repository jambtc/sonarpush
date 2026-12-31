"""Synthetic explanation contexts, persisted reloads and safe presentation (#37)."""

from copy import deepcopy
from datetime import timedelta

import pytest

from app.api import catalog
from app.services import loudness, master_explain, master_metrics
from tests import test_validation_explain_0104 as single
from tests import test_version_compare_0104 as comparison

archive_env = comparison.archive_env
CUSTOM = {
    "id": "custom",
    "loudness_min": -16,
    "loudness_max": -14,
    "true_peak_ceiling": -1,
}


@pytest.fixture
def versions(db_session, user, archive_env, monkeypatch):
    monkeypatch.setattr(
        master_explain,
        "generate",
        lambda prompt: (
            "Synthetic comparison" if "Versione A:" in prompt else "Synthetic single"
        ),
    )
    track, a, b = comparison._two_versions(db_session, user, archive_env, monkeypatch)
    track.selected_master_media_id = a.id
    db_session.commit()
    return track, a, b


def make_both(client, track, a, b):
    one = single._post(client, a.id)
    pair = comparison._post_pair(client, track.id, a.id, b.id)
    assert one.status_code == pair.status_code == 200, (one.text, pair.text)
    return one.json(), pair.json()


def test_reload_preserves_both_dates_versions_profile_and_order(
    logged_client,
    db_session,
    versions,
    monkeypatch,
):
    track, a, b = versions
    one, pair = make_both(logged_client, track, a, b)
    assert f"Versione v{a.version}" in one["context_label"]
    assert f"Versioni v{a.version} / v{b.version}" in pair["context_label"]
    assert "Streaming generico" in pair["context_label"]
    assert one["created_at"] and pair["created_at"]
    monkeypatch.setattr(
        master_explain, "generate", lambda _: pytest.fail("Reload called AI")
    )
    db_session.expire_all()
    page = logged_client.get(f"/brani/{track.id}?compare_a={a.id}&compare_b={b.id}").text
    assert one["context_label"] in page and pair["context_label"] in page
    assert "Synthetic single" in page and "Synthetic comparison" in page
    reverse = logged_client.get(
        f"/brani/{track.id}?compare_a={b.id}&compare_b={a.id}"
    ).text
    assert "Synthetic single" in reverse and "Synthetic comparison" not in reverse


@pytest.mark.parametrize(
    "change", ["metrics", "revision", "profile", "custom", "loudness"]
)
def test_changed_context_hides_both_without_erasing_saved_results(
    logged_client,
    db_session,
    versions,
    change,
):
    track, a, b = versions
    if change == "custom":
        track.mastering_profile = dict(CUSTOM)
        db_session.commit()
    make_both(logged_client, track, a, b)
    row = master_metrics.analysis_for(db_session, a)
    original = deepcopy(row.explanation)
    if change == "metrics":
        row.metrics = {**row.metrics, "rms_dbfs": row.metrics["rms_dbfs"] - 0.5}
    elif change == "revision":
        row.created_at += timedelta(seconds=1)
    elif change == "profile":
        track.mastering_profile = {"id": "classical"}
    elif change == "custom":
        track.mastering_profile = {**CUSTOM, "true_peak_ceiling": -2}
    else:
        measure = loudness.analysis_for(db_session, a)
        measure.integrated_lufs -= 0.5
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}?compare_a={a.id}&compare_b={b.id}").text
    assert "Synthetic single" not in page and "Synthetic comparison" not in page
    db_session.refresh(row)
    assert row.explanation == original
    assert track.comparison_explanations


def test_comparison_persists_without_detailed_metrics(
    logged_client,
    db_session,
    versions,
):
    track, a, b = versions
    db_session.delete(master_metrics.analysis_for(db_session, a))
    db_session.commit()
    response = comparison._post_pair(logged_client, track.id, a.id, b.id)
    assert response.status_code == 200, response.text
    db_session.expire_all()
    assert (
        "Synthetic comparison"
        in logged_client.get(f"/brani/{track.id}?compare_a={a.id}&compare_b={b.id}").text
    )


@pytest.mark.parametrize("pair", [False, True])
def test_plain_text_survives_reload_without_becoming_html(
    logged_client,
    db_session,
    versions,
    monkeypatch,
    pair,
):
    track, a, b = versions
    monkeypatch.setattr(
        master_explain, "generate", lambda _: '<img src=x onerror="alert(1)">'
    )
    response = (
        comparison._post_pair(logged_client, track.id, a.id, b.id)
        if pair
        else single._post(logged_client, a.id)
    )
    assert response.status_code == 200
    page = logged_client.get(f"/brani/{track.id}?compare_a={a.id}&compare_b={b.id}").text
    assert '<img src=x onerror="alert(1)">' not in page
    assert "&lt;img src=x onerror=" in page


@pytest.mark.parametrize("pair", [False, True])
def test_changes_during_generation_are_not_saved(
    logged_client,
    db_session,
    versions,
    monkeypatch,
    pair,
):
    track, a, b = versions

    def generate(_):
        track.mastering_profile = {"id": "classical"}
        db_session.commit()
        return "Synthetic stale text"

    monkeypatch.setattr(master_explain, "generate", generate)
    response = (
        comparison._post_pair(logged_client, track.id, a.id, b.id)
        if pair
        else single._post(logged_client, a.id)
    )
    assert response.status_code == 409, response.text
    assert not master_metrics.analysis_for(db_session, a).explanation
    assert not track.comparison_explanations


@pytest.mark.parametrize("pair", [False, True])
def test_csrf_rejected_without_generation_or_storage(
    logged_client,
    db_session,
    versions,
    monkeypatch,
    pair,
):
    track, a, b = versions
    monkeypatch.setattr(
        master_explain, "generate", lambda _: pytest.fail("No CSRF called AI")
    )
    url = (
        f"/api/catalog/tracks/{track.id}/comparison-explanation"
        if pair
        else f"/api/catalog/media/{a.id}/explanation"
    )
    response = logged_client.post(url, json={"a": a.id, "b": b.id} if pair else {})
    assert response.status_code in (400, 403)
    assert catalog.media_dict(db_session, a)["explanation"] is None
    assert not track.comparison_explanations


@pytest.mark.parametrize("pair", [False, True])
def test_anonymous_requests_cannot_generate_or_store(
    client,
    db_session,
    versions,
    monkeypatch,
    pair,
):
    track, a, b = versions
    monkeypatch.setattr(
        master_explain, "generate", lambda _: pytest.fail("Anonymous request called AI")
    )
    url = (
        f"/api/catalog/tracks/{track.id}/comparison-explanation"
        if pair
        else f"/api/catalog/media/{a.id}/explanation"
    )
    response = client.post(url, json={"a": a.id, "b": b.id} if pair else {})
    assert response.status_code == 401
    assert catalog.media_dict(db_session, a)["explanation"] is None
    assert not track.comparison_explanations
