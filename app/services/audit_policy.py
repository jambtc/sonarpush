"""Quali eventi restano nel registro del database (SIP-0087).

Nel database solo le operazioni sensibili: accessi, file che escono dal
sistema, eliminazioni, consegna e identita' della release. Gli altri eventi
vanno nel log dell'applicazione con gli stessi dati.

Il filtro sta qui, agganciato alla sessione, e non in ognuno dei punti che
registrano un evento: un punto nuovo non puo' dimenticarsene.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

log = logging.getLogger("sonarpush.audit")

AUDIT_TABLE = "audit_events"

SENSITIVE_KINDS = frozenset(
    {
        # Accessi.
        "auth.login",
        "auth.failed",
        "auth.blocked",
        "rate_limit.exceeded",
        # File che escono dal sistema.
        "archive.downloaded",
        "distribution.downloaded",
        # Eliminazioni.
        "archive.deleted",
        "track.deleted",
        "stems.run_deleted",
        "collection.deleted",
        "artist_profile.deleted",
        "business_party.deleted",
        "rights.document_removed",
        # Consegna e identita' della release.
        "distribution.approved",
        "distribution.submitted",
        "distribution.discarded",
        "identifier.confirmed",
        "release.state",
        "track.updated",
        "rights.document_added",
        # La potatura del registro stesso.
        "audit.purged",
    }
)


def is_sensitive(kind: str | None) -> bool:
    return kind in SENSITIVE_KINDS


def divert_routine_events(session: Session, flush_context, instances) -> None:
    """Toglie dal salvataggio gli eventi non sensibili e li scrive nel log."""
    for obj in list(session.new):
        if getattr(obj, "__tablename__", None) != AUDIT_TABLE:
            continue
        if is_sensitive(obj.kind):
            continue
        log.info("audit kind=%s subject=%s detail=%s", obj.kind, obj.subject, obj.detail)
        session.expunge(obj)
