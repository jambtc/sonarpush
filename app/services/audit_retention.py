"""Applica la conservazione dell'audit dichiarata da SIP-0015 (SIP-0055).

Era dichiarata e basta: una dichiarazione non mantenuta e' peggio di una
assente, perche' chi la legge conclude che dopo due anni quei dati non ci sono
piu'.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent
from app.services.audit_policy import SENSITIVE_KINDS


def cutoff(now: datetime | None = None) -> datetime | None:
    """La data oltre la quale un evento non si conserva, None se disattivata."""
    months = get_settings().sp_audit_retention_months
    if months <= 0:
        return None
    # Mesi come trenta giorni: la conservazione e' una soglia, non una
    # scadenza contrattuale, e un calendario esatto qui non cambia niente.
    return (now or datetime.now(UTC)) - timedelta(days=30 * months)


def purge(session: Session, now: datetime | None = None) -> dict:
    """Rimuove a blocchi, con un tetto per esecuzione.

    Una cancellazione da milioni di righe in una transazione sola tiene un
    lucchetto sulla tabella, e l'audit viene scritto da ogni operazione:
    bloccarlo significa bloccare l'applicazione. Quel che resta lo rimuove
    l'esecuzione del giorno dopo.
    """
    limit = cutoff(now)
    stamp = limit.isoformat() if limit else None
    # Gli eventi non sensibili non si conservano a nessuna eta' (SIP-0087):
    # qui spariscono anche quelli salvati prima che esistesse il filtro.
    expired: ColumnElement[bool] = AuditEvent.kind.not_in(SENSITIVE_KINDS)
    if limit is not None:
        expired = or_(expired, AuditEvent.created_at < limit)

    batch = max(1, get_settings().sp_audit_purge_batch)
    ids = list(
        session.scalars(
            select(AuditEvent.id).where(expired).order_by(AuditEvent.id).limit(batch)
        )
    )
    if not ids:
        return {"removed": 0, "cutoff": stamp}

    session.execute(delete(AuditEvent).where(AuditEvent.id.in_(ids)))
    # Un audit che si pota da solo senza lasciare traccia della potatura e' un
    # audit in cui manca l'operazione piu' delicata. L'evento invecchia come
    # gli altri, e un giorno sara' rimosso a sua volta.
    session.add(
        AuditEvent(
            kind="audit.purged",
            subject=f"before:{limit.date().isoformat()}" if limit else "routine",
            detail=f"removed={len(ids)}",
        )
    )
    return {"removed": len(ids), "cutoff": stamp}
