"""Issue #68: renaming a business party to a name already taken."""

from __future__ import annotations

import pytest
from sqlalchemy import event, select

from app.models import AuditEvent, BusinessParty
from app.services import business_parties
from tests.conftest import _csrf_from

# Differs from "Alpha Records" only by case and whitespace.
DUPLICATE = "  aLPHA \t  records "


def _party(db_session, user, name):
    return business_parties.create(
        db_session, user.id, name=name, roles=["label"], website="", notes=""
    )


def _stored(db_session, party_id):
    table = BusinessParty.__table__
    query = select(table).where(table.c.id == party_id)
    return dict(db_session.execute(query).mappings().one())


def _in_memory(party):
    return {c.key: getattr(party, c.key) for c in BusinessParty.__table__.columns}


def _track_audits(db_session):
    """Collect audit kinds as they are added.

    Routine events are diverted to the log before flush, so querying the audit
    table would not show whether an update was audited.
    """
    kinds = []

    def collect(session, instance):
        if isinstance(instance, AuditEvent):
            kinds.append(instance.kind)

    event.listen(db_session, "after_attach", collect)
    return kinds


@pytest.mark.parametrize("autoflush", [True, False])
def test_duplicate_rename_changes_nothing(db_session, user, autoflush):
    db_session.autoflush = autoflush
    _party(db_session, user, "Alpha Records")
    target = _party(db_session, user, "Beta Records")
    db_session.commit()
    stored = _stored(db_session, target.id)
    loaded = _in_memory(target)
    audits = _track_audits(db_session)

    with pytest.raises(business_parties.BusinessPartyError):
        business_parties.update(
            db_session,
            target,
            user.id,
            name=DUPLICATE,
            roles=["distributor"],
            website="https://example.invalid",
            notes="Synthetic",
        )

    assert not db_session.is_modified(target)
    assert _in_memory(target) == loaded
    assert _stored(db_session, target.id) == stored
    assert audits == []
    # The session stays usable without a rollback.
    _party(db_session, user, "Gamma Records")
    db_session.commit()
    assert len(business_parties.list_all(db_session)) == 3


def test_unique_rename_updates_roles_and_metadata(db_session, user):
    party = _party(db_session, user, "Beta Records")
    db_session.commit()
    audits = _track_audits(db_session)

    business_parties.update(
        db_session,
        party,
        user.id,
        name="  Delta   Records ",
        roles=["distributor", "collecting"],
        website="https://example.invalid",
        notes="Synthetic",
    )
    db_session.commit()

    stored = _stored(db_session, party.id)
    assert stored["name"] == "Delta Records"
    assert stored["name_key"] == "delta records"
    assert stored["website"] == "https://example.invalid"
    assert stored["notes"] == "Synthetic"
    assert stored["is_label"] is False
    assert stored["is_distributor"] is True
    assert stored["is_collecting"] is True
    assert audits == ["business_party.updated"]


def test_own_name_in_another_form_is_allowed(db_session, user):
    party = _party(db_session, user, "Beta Records")
    db_session.commit()

    business_parties.update(
        db_session,
        party,
        user.id,
        name="  beta   RECORDS ",
        roles=["label"],
        website="",
        notes="",
    )
    db_session.commit()

    stored = _stored(db_session, party.id)
    assert stored["name"] == "beta RECORDS"
    assert stored["name_key"] == "beta records"


@pytest.mark.parametrize("autoflush", [True, False])
def test_duplicate_rename_route_returns_409(logged_client, db_session, user, autoflush):
    db_session.autoflush = autoflush
    _party(db_session, user, "Alpha Records")
    target = _party(db_session, user, "Beta Records")
    db_session.commit()
    stored = _stored(db_session, target.id)
    token = _csrf_from(logged_client.get("/").text)

    response = logged_client.put(
        f"/api/catalog/parties/{target.id}",
        json={"name": DUPLICATE, "roles": ["distributor"], "website": "", "notes": ""},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 409, response.text
    assert not db_session.is_modified(target)
    assert _stored(db_session, target.id) == stored
