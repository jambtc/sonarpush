"""Nel database solo gli eventi sensibili (SIP-0087)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from app.models import AuditEvent
from app.services import audit_policy

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def test_a_sensitive_event_is_saved(db_session):
    db_session.add(AuditEvent(kind="track.deleted", subject="track:1", detail="user=1"))
    db_session.commit()
    assert db_session.query(AuditEvent).filter_by(kind="track.deleted").count() == 1


def test_a_routine_event_goes_to_the_log_only(db_session, caplog):
    caplog.set_level("INFO", logger="sonarpush.audit")
    db_session.add(AuditEvent(kind="archive.uploaded", subject="media:7", detail="v=2"))
    db_session.commit()
    assert db_session.query(AuditEvent).filter_by(kind="archive.uploaded").count() == 0
    assert "kind=archive.uploaded subject=media:7 detail=v=2" in caplog.text


def test_a_routine_event_does_not_drag_the_sensitive_one(db_session):
    db_session.add(AuditEvent(kind="collection.created", subject="collection:1"))
    db_session.add(AuditEvent(kind="auth.failed", subject="login"))
    db_session.commit()
    kinds = {row.kind for row in db_session.query(AuditEvent)}
    assert "auth.failed" in kinds and "collection.created" not in kinds


def test_every_sensitive_kind_is_really_recorded_somewhere():
    """Un errore di battitura farebbe sparire un evento sensibile dal database."""
    source = "\n".join(
        path.read_text() for path in APP.rglob("*.py") if path.name != "audit_policy.py"
    )
    written = set(re.findall(r'kind="([a-z_]+\.[a-z_]+)"', source))
    assert audit_policy.SENSITIVE_KINDS - written == set()


def test_access_deletion_and_delivery_are_sensitive():
    for kind in (
        "auth.login",
        "auth.failed",
        "archive.downloaded",
        "archive.deleted",
        "track.deleted",
        "distribution.submitted",
        "audit.purged",
    ):
        assert audit_policy.is_sensitive(kind)
    assert not audit_policy.is_sensitive("archive.uploaded")


def test_every_service_rotates_its_logs():
    """Il log dell'app sostituisce l'audit di routine: non deve crescere senza fine."""
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    for name, service in compose["services"].items():
        logging = service.get("logging") or {}
        assert logging.get("driver") == "json-file", name
        assert logging["options"]["max-size"] and logging["options"]["max-file"], name
