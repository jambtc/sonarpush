"""SIP-0050: le regolazioni salvate dall'autore, nessuna di sistema."""

from __future__ import annotations

import pytest

from app.models import EqPreset, User
from app.services import eq_mastering
from tests.conftest import _csrf_from


def _gains(value: float = 0.0) -> dict:
    return {key: value for key in eq_mastering.BAND_KEYS}


@pytest.fixture
def headers(logged_client):
    return {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}


# ── salvataggio ─────────────────────────────────────────────────────────────


def test_a_preset_is_saved_with_every_band(db_session, user):
    saved = eq_mastering.save_preset(db_session, user.id, "il mio scuro", _gains(-3))
    db_session.commit()
    assert saved["name"] == "il mio scuro"
    assert set(saved["gains"]) == set(eq_mastering.BAND_KEYS)
    assert saved["gains"][eq_mastering.BAND_KEYS[0]] == -3


def test_the_same_name_overwrites_instead_of_piling_up(db_session, user):
    """Si sta salvando la stessa regolazione dopo averla ritoccata."""
    eq_mastering.save_preset(db_session, user.id, "scuro", _gains(-3))
    eq_mastering.save_preset(db_session, user.id, "scuro", _gains(-6))
    db_session.commit()
    rows = eq_mastering.presets_for(db_session, user.id)
    assert len(rows) == 1
    assert rows[0]["gains"][eq_mastering.BAND_KEYS[0]] == -6


def test_a_nameless_preset_is_refused(db_session, user):
    with pytest.raises(eq_mastering.EqMasteringError):
        eq_mastering.save_preset(db_session, user.id, "   ", _gains())


def test_gains_out_of_range_are_refused(db_session, user):
    """Un preset non aggira i controlli dell'equalizzatore."""
    with pytest.raises(eq_mastering.EqMasteringError):
        eq_mastering.save_preset(db_session, user.id, "troppo", _gains(99))


def test_a_missing_band_is_refused(db_session, user):
    gains = _gains()
    gains.pop(eq_mastering.BAND_KEYS[0])
    with pytest.raises(eq_mastering.EqMasteringError):
        eq_mastering.save_preset(db_session, user.id, "monco", gains)


# ── appartenenza ────────────────────────────────────────────────────────────


def test_presets_of_another_author_are_not_listed(db_session, user):
    other = User(email="altro@example.com", password_hash="x")
    db_session.add(other)
    db_session.flush()
    eq_mastering.save_preset(db_session, other.id, "suo", _gains(-2))
    db_session.commit()
    assert eq_mastering.presets_for(db_session, user.id) == []


def test_a_preset_of_another_author_cannot_be_deleted(db_session, user):
    other = User(email="altro@example.com", password_hash="x")
    db_session.add(other)
    db_session.flush()
    saved = eq_mastering.save_preset(db_session, other.id, "suo", _gains(-2))
    db_session.commit()
    assert eq_mastering.delete_preset(db_session, user.id, saved["id"]) is False
    assert db_session.get(EqPreset, saved["id"]) is not None


# ── le rotte ────────────────────────────────────────────────────────────────


def test_the_routes_save_list_and_delete(logged_client, headers):
    saved = logged_client.post(
        "/api/catalog/eq-presets",
        json={"name": "dal browser", "gains": _gains(1.5)},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    listed = logged_client.get("/api/catalog/eq-presets").json()["presets"]
    assert [row["name"] for row in listed] == ["dal browser"]
    gone = logged_client.delete(
        f"/api/catalog/eq-presets/{saved.json()['id']}", headers=headers
    )
    assert gone.status_code == 200
    assert logged_client.get("/api/catalog/eq-presets").json()["presets"] == []


def test_the_routes_need_a_session(logged_client, headers):
    logged_client.cookies.clear()
    assert logged_client.get("/api/catalog/eq-presets").status_code == 401
    refused = logged_client.post(
        "/api/catalog/eq-presets",
        json={"name": "x", "gains": _gains()},
        headers=headers,
    )
    assert refused.status_code in (401, 403)


def test_deleting_a_missing_preset_is_a_404(logged_client, headers):
    assert (
        logged_client.delete(
            "/api/catalog/eq-presets/999999", headers=headers
        ).status_code
        == 404
    )


# ── la scheda ───────────────────────────────────────────────────────────────


def test_the_dossier_carries_the_presets(logged_client, db_session, headers, monkeypatch):
    from app.models import Track

    monkeypatch.setattr(eq_mastering.get_settings(), "sp_eq_mastering_enabled", True)

    row = Track(title="Con preset", catalog={})
    db_session.add(row)
    db_session.commit()
    saved = logged_client.post(
        "/api/catalog/eq-presets",
        json={"name": "mio", "gains": _gains(2)},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    data = logged_client.get(f"/api/catalog/tracks/{row.id}").json()
    assert [p["name"] for p in data["eq_presets"]] == ["mio"]


def test_no_preset_is_written_by_the_code(db_session, user):
    """Un elenco vuoto resta vuoto: erano quelli di sistema il problema."""
    assert eq_mastering.presets_for(db_session, user.id) == []
