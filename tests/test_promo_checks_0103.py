"""SIP-0103: what a post needs before publishing it by hand."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import Track
from app.services import promo_checks

NOW = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)


def _by_key(rows):
    return {row["key"]: row for row in rows}


def _video(hours_left):
    return {
        "available": True,
        "video_kind": {
            "kind": "promo",
            "expires_at": (NOW + timedelta(hours=hours_left)).isoformat(),
        },
    }


def test_an_empty_kit_is_missing_its_text_link_and_media(monkeypatch):
    monkeypatch.setattr("app.services.promo_checks.g.now", lambda: NOW)
    rows = _by_key(promo_checks.rows({}, [], []))
    assert [rows[k]["state"] for k in ("text", "link", "media")] == ["missing"] * 3
    assert rows["video"]["state"] == "optional"
    assert rows["canvas"]["state"] == "missing"


def test_a_ready_kit(monkeypatch):
    monkeypatch.setattr("app.services.promo_checks.g.now", lambda: NOW)
    kit = {"has_text": True, "text": "Ciao", "link": "https://x", "media": [{"id": 1}]}
    rows = _by_key(
        promo_checks.rows(kit, [_video(20)], [{"key": "canvas", "state": "skipped"}])
    )
    assert {row["state"] for row in rows.values()} == {"ready"}


def test_a_video_about_to_expire_asks_to_download_it(monkeypatch):
    monkeypatch.setattr("app.services.promo_checks.g.now", lambda: NOW)
    row = _by_key(promo_checks.rows({}, [_video(1)], []))["video"]
    assert row["state"] == "check" and row["note"] == "expiring"


def test_the_canvas_state_comes_from_the_images_tab():
    rows = _by_key(promo_checks.rows({}, [], [{"key": "canvas", "state": "check"}]))
    assert rows["canvas"]["state"] == "check"


def test_the_promotion_tab_shows_the_checklist(logged_client, db_session):
    track = Track(title="Da promuovere", catalog={})
    db_session.add(track)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    promo = page.split('id="promozione"', 1)[1].split("Prepara il post", 1)[0]
    assert "Prima di pubblicare" in promo
    text = promo.split('data-check="text"', 1)[1].split("</li>", 1)[0]
    assert 'data-goto-tab="promotion-text"' in text
    link = promo.split('data-check="link"', 1)[1].split("</li>", 1)[0]
    assert 'data-goto-tab="identificativi"' in link
    assert 'id="promotion-text"' in page
