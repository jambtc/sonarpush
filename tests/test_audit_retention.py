"""SIP-0055: la conservazione dell'audit viene applicata davvero."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.models import AuditEvent
from app.services import audit_retention


def _event(session, when: datetime, kind: str = "prova") -> AuditEvent:
    row = AuditEvent(kind=kind, subject="x", detail="")
    session.add(row)
    session.flush()
    row.created_at = when
    session.flush()
    return row


@pytest.fixture
def retention(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_audit_retention_months", 24)
    monkeypatch.setattr(settings, "sp_audit_purge_batch", 5000)
    return settings


# ── cosa viene rimosso ──────────────────────────────────────────────────────


def test_an_event_older_than_the_retention_goes(db_session, retention):
    old = _event(db_session, datetime.now(UTC) - timedelta(days=30 * 25))
    result = audit_retention.purge(db_session)
    db_session.commit()
    assert result["removed"] == 1
    assert db_session.get(AuditEvent, old.id) is None


def test_a_recent_event_stays(db_session, retention):
    fresh = _event(db_session, datetime.now(UTC) - timedelta(days=10))
    audit_retention.purge(db_session)
    db_session.commit()
    assert db_session.get(AuditEvent, fresh.id) is not None


def test_nothing_to_remove_is_not_an_error(db_session, retention):
    _event(db_session, datetime.now(UTC))
    assert audit_retention.purge(db_session)["removed"] == 0


# ── a blocchi ───────────────────────────────────────────────────────────────


def test_it_stops_at_the_batch_and_leaves_the_rest(db_session, retention, monkeypatch):
    """Una cancellazione enorme in una transazione blocca l'applicazione."""
    monkeypatch.setattr(get_settings(), "sp_audit_purge_batch", 2)
    for _ in range(5):
        _event(db_session, datetime.now(UTC) - timedelta(days=30 * 30))
    assert audit_retention.purge(db_session)["removed"] == 2
    db_session.commit()
    remaining = db_session.query(AuditEvent).filter(AuditEvent.kind == "prova").count()
    assert remaining == 3


def test_a_second_pass_takes_the_next_block(db_session, retention, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_audit_purge_batch", 2)
    for _ in range(3):
        _event(db_session, datetime.now(UTC) - timedelta(days=30 * 30))
    audit_retention.purge(db_session)
    db_session.commit()
    assert audit_retention.purge(db_session)["removed"] == 1


# ── traccia ─────────────────────────────────────────────────────────────────


def test_the_purge_records_itself(db_session, retention):
    """Manca proprio l'operazione piu' delicata, senza."""
    _event(db_session, datetime.now(UTC) - timedelta(days=30 * 30))
    audit_retention.purge(db_session)
    db_session.commit()
    trace = db_session.query(AuditEvent).filter(AuditEvent.kind == "audit.purged").one()
    assert "removed=1" in trace.detail
    assert trace.subject.startswith("before:")


# ── disattivata ─────────────────────────────────────────────────────────────


def test_at_zero_nothing_is_removed(db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_audit_retention_months", 0)
    old = _event(db_session, datetime.now(UTC) - timedelta(days=30 * 100))
    result = audit_retention.purge(db_session)
    db_session.commit()
    assert result["removed"] == 0
    assert result["cutoff"] is None
    assert db_session.get(AuditEvent, old.id) is not None


def test_the_cutoff_follows_the_configured_months(monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_audit_retention_months", 1)
    now = datetime(2026, 9, 21, tzinfo=UTC)
    assert audit_retention.cutoff(now) == now - timedelta(days=30)


# ── pianificazione ──────────────────────────────────────────────────────────


def test_the_task_runs_once_a_day(monkeypatch):
    monkeypatch.setenv("SP_SCHEDULER_ENABLED", "1")
    get_settings.cache_clear()
    import importlib

    from app.workers import celery_app as module

    importlib.reload(module)
    schedule = module.celery_app.conf.beat_schedule
    assert schedule["audit-purge"]["task"] == "app.workers.tasks.purge_audit"
    assert schedule["audit-purge"]["schedule"] == 24 * 60 * 60
    get_settings.cache_clear()
