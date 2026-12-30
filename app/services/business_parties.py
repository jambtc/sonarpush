"""Etichette, distributori ed enti di collecting (SIP-0059).

Un soggetto solo con piu' ruoli, non tre tabelle: DistroKid e' etichetta e
distributore insieme, e due righe vorrebbero dire due indirizzi da tenere
allineati a mano. L'interfaccia resta divisa in tre, come chiesto.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, BusinessParty, Track

ROLES = {
    "label": ("is_label", "Etichetta"),
    "distributor": ("is_distributor", "Distributore"),
    "collecting": ("is_collecting", "Ente di collecting"),
}
# Dove il nome di un soggetto finisce nel catalogo di un brano: serve a dire
# se e' in uso prima di eliminarlo.
ROLE_FIELDS = {
    "label": ("label",),
    "distributor": ("distributor",),
    "collecting": (),
}


class BusinessPartyError(ValueError):
    pass


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def payload(party: BusinessParty) -> dict:
    return {
        "id": party.id,
        "name": party.name,
        "website": party.website,
        "notes": party.notes,
        "roles": [key for key, (attr, _) in ROLES.items() if getattr(party, attr)],
        "updated_at": party.updated_at.isoformat(),
    }


def list_all(session: Session, role: str | None = None) -> list[dict]:
    query = select(BusinessParty).order_by(BusinessParty.name)
    if role is not None:
        if role not in ROLES:
            raise BusinessPartyError("Ruolo non riconosciuto.")
        query = query.where(getattr(BusinessParty, ROLES[role][0]).is_(True))
    return [payload(row) for row in session.scalars(query)]


def names_for(session: Session, role: str) -> list[str]:
    return [row["name"] for row in list_all(session, role)]


def _apply(party: BusinessParty, name: str, roles: list[str], website: str, notes: str):
    clean_name = " ".join((name or "").split())
    if not clean_name:
        raise BusinessPartyError("Il nome è obbligatorio.")
    if len(clean_name) > 255:
        raise BusinessPartyError("Nome troppo lungo.")
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise BusinessPartyError("Ruolo non riconosciuto.")
    if not roles:
        # Senza ruoli non comparirebbe in nessun elenco: sarebbe un dato
        # scritto e irraggiungibile.
        raise BusinessPartyError("Serve almeno un ruolo.")
    site = (website or "").strip()
    if site:
        parsed = urlsplit(site)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise BusinessPartyError("Il sito deve essere un indirizzo https.")
        if len(site) > 512:
            raise BusinessPartyError("Indirizzo troppo lungo.")
    party.name = clean_name
    party.name_key = name_key(clean_name)
    party.website = site
    party.notes = (notes or "")[:1000]
    for key, (attr, _) in ROLES.items():
        setattr(party, attr, key in roles)


def create(session: Session, user_id: int, **fields) -> BusinessParty:
    party = BusinessParty()
    _apply(party, **fields)
    if session.scalar(
        select(BusinessParty).where(BusinessParty.name_key == party.name_key)
    ):
        raise BusinessPartyError("Esiste già un soggetto con questo nome.")
    session.add(party)
    session.flush()
    session.add(
        AuditEvent(
            kind="business_party.created",
            subject=f"party:{party.id}",
            detail=f"user={user_id}",
        )
    )
    return party


def update(
    session: Session, party: BusinessParty, user_id: int, **fields
) -> BusinessParty:
    # Validate a transient candidate before a query can autoflush the real row.
    candidate = BusinessParty()
    _apply(candidate, **fields)
    clash = session.scalar(
        select(BusinessParty).where(
            BusinessParty.name_key == candidate.name_key, BusinessParty.id != party.id
        )
    )
    if clash:
        raise BusinessPartyError("Esiste già un soggetto con questo nome.")
    _apply(party, **fields)
    session.add(
        AuditEvent(
            kind="business_party.updated",
            subject=f"party:{party.id}",
            detail=f"user={user_id}",
        )
    )
    session.flush()
    return party


def usage(session: Session, party: BusinessParty) -> int:
    """Quanti brani nominano questo soggetto nel loro catalogo."""
    fields = {f for key in ROLES for f in ROLE_FIELDS[key]}
    used = 0
    for track in session.scalars(select(Track)):
        catalog = track.catalog or {}
        if any(catalog.get(field) == party.name for field in fields):
            used += 1
            continue
        deposit = catalog.get("deposit")
        if isinstance(deposit, dict) and deposit.get("entity") == party.name:
            used += 1
    return used


def delete(session: Session, party: BusinessParty, user_id: int) -> None:
    if usage(session, party):
        raise BusinessPartyError("Soggetto usato da un brano: non si elimina.")
    session.add(
        AuditEvent(
            kind="business_party.deleted",
            subject=f"party:{party.id}",
            detail=f"user={user_id} name={party.name}",
        )
    )
    session.delete(party)
