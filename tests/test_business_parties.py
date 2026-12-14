"""SIP-0059: etichette, distributori ed enti di collecting."""

from __future__ import annotations

import pytest

from app.models import BusinessParty, Track
from app.services import business_parties
from tests.conftest import _csrf_from


@pytest.fixture
def headers(logged_client):
    return {"X-CSRF-Token": _csrf_from(logged_client.get("/").text)}


def _party(db_session, name="DistroKid", roles=("label", "distributor")):
    return business_parties.create(
        db_session, 1, name=name, roles=list(roles), website="", notes=""
    )


# ── un soggetto, piu' ruoli ─────────────────────────────────────────────────


def test_one_party_can_be_two_things(db_session):
    """DistroKid e' etichetta e distributore: due righe sarebbero due indirizzi."""
    _party(db_session)
    db_session.commit()
    labels = business_parties.list_all(db_session, "label")
    distributors = business_parties.list_all(db_session, "distributor")
    assert [p["name"] for p in labels] == ["DistroKid"]
    assert [p["name"] for p in distributors] == ["DistroKid"]
    assert labels[0]["id"] == distributors[0]["id"]


def test_a_list_shows_only_its_role(db_session):
    _party(db_session, "Solo Ente", roles=["collecting"])
    db_session.commit()
    assert business_parties.list_all(db_session, "label") == []
    assert len(business_parties.list_all(db_session, "collecting")) == 1


def test_a_party_without_roles_is_refused(db_session):
    """Non comparirebbe in nessun elenco: sarebbe scritto e irraggiungibile."""
    with pytest.raises(business_parties.BusinessPartyError):
        business_parties.create(
            db_session, 1, name="Nessuno", roles=[], website="", notes=""
        )


def test_removing_the_last_role_is_refused(db_session):
    party = _party(db_session, "Una Cosa", roles=["label"])
    db_session.commit()
    with pytest.raises(business_parties.BusinessPartyError):
        business_parties.update(
            db_session, party, 1, name=party.name, roles=[], website="", notes=""
        )


def test_the_same_name_twice_is_refused(db_session):
    _party(db_session, "Doppio")
    db_session.commit()
    with pytest.raises(business_parties.BusinessPartyError):
        _party(db_session, "  doppio  ")


def test_a_website_must_be_https(db_session):
    with pytest.raises(business_parties.BusinessPartyError):
        business_parties.create(
            db_session,
            1,
            name="Insicuro",
            roles=["label"],
            website="http://esempio.it",
            notes="",
        )


# ── uso ed eliminazione ─────────────────────────────────────────────────────


def test_a_party_used_by_a_track_is_not_deletable(db_session):
    party = _party(db_session, "In Uso", roles=["label"])
    db_session.add(Track(title="Suo", catalog={"label": "In Uso"}))
    db_session.commit()
    assert business_parties.usage(db_session, party) == 1
    with pytest.raises(business_parties.BusinessPartyError):
        business_parties.delete(db_session, party, 1)


def test_an_entity_named_in_a_deposit_counts_as_used(db_session):
    party = _party(db_session, "Soundreef", roles=["collecting"])
    db_session.add(
        Track(title="Depositato", catalog={"deposit": {"entity": "Soundreef"}})
    )
    db_session.commit()
    assert business_parties.usage(db_session, party) == 1


def test_an_unused_party_is_deleted(db_session):
    party = _party(db_session, "Mai Usato", roles=["label"])
    db_session.commit()
    business_parties.delete(db_session, party, 1)
    db_session.commit()
    assert db_session.get(BusinessParty, party.id) is None


# ── le pagine ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "kind,label",
    [("etichette", "Etichette"), ("distributori", "Distributori"), ("enti", "Enti")],
)
def test_each_register_has_its_page(logged_client, db_session, kind, label):
    _party(db_session, "Presente", roles=["label", "distributor", "collecting"])
    db_session.commit()
    page = logged_client.get(f"/anagrafiche/{kind}")
    assert page.status_code == 200
    assert label in page.text
    assert "Presente" in page.text
    # L'elenco e' un elenco: il modulo sta nella sua pagina.
    assert "data-party-form" not in page.text


def test_a_party_appears_only_in_its_lists(logged_client, db_session):
    _party(db_session, "Solo Etichetta", roles=["label"])
    db_session.commit()
    assert "Solo Etichetta" in logged_client.get("/anagrafiche/etichette").text
    assert "Solo Etichetta" not in logged_client.get("/anagrafiche/enti").text


def test_an_unknown_register_is_a_404(logged_client):
    assert logged_client.get("/anagrafiche/qualcosa").status_code == 404


def test_the_creation_page_preselects_the_role(logged_client):
    page = logged_client.get("/anagrafiche/distributori/nuovo").text
    block = page.split('value="distributor"', 1)[1].split(">", 1)[0]
    assert "checked" in block


def test_the_detail_page_reads_without_fields(logged_client, db_session):
    party = _party(db_session, "Da Leggere", roles=["label"])
    db_session.commit()
    page = logged_client.get(f"/anagrafiche/etichette/{party.id}").text
    read = page.split("data-party-read", 1)[1].split("</section>", 1)[0]
    assert "<input" not in read
    assert "Da Leggere" in read


def test_the_pages_need_a_session(logged_client, db_session):
    party = _party(db_session, "Protetto", roles=["label"])
    db_session.commit()
    logged_client.cookies.clear()
    for path in (
        "/anagrafiche/etichette",
        "/anagrafiche/etichette/nuovo",
        f"/anagrafiche/etichette/{party.id}",
    ):
        got = logged_client.get(path, follow_redirects=False)
        assert got.status_code in (302, 303, 307, 401), path


# ── le rotte ────────────────────────────────────────────────────────────────


def test_the_routes_create_update_and_delete(logged_client, headers):
    made = logged_client.post(
        "/api/catalog/parties",
        json={"name": "Via API", "roles": ["label"], "website": "", "notes": ""},
        headers=headers,
    )
    assert made.status_code == 200, made.text
    party_id = made.json()["id"]

    changed = logged_client.put(
        f"/api/catalog/parties/{party_id}",
        json={
            "name": "Via API",
            "roles": ["label", "distributor"],
            "website": "https://esempio.it",
            "notes": "",
        },
        headers=headers,
    )
    assert changed.status_code == 200
    assert set(changed.json()["roles"]) == {"label", "distributor"}

    gone = logged_client.delete(
        f"/api/catalog/parties/{party_id}", headers=headers
    )
    assert gone.status_code == 200


def test_a_party_without_roles_is_refused_by_the_route(logged_client, headers):
    refused = logged_client.post(
        "/api/catalog/parties",
        json={"name": "Nessun ruolo", "roles": [], "website": "", "notes": ""},
        headers=headers,
    )
    assert refused.status_code == 409


# ── nella scheda ────────────────────────────────────────────────────────────


def test_the_dossier_carries_the_three_lists(logged_client, db_session):
    _party(db_session, "Un Soggetto", roles=["label", "collecting"])
    row = Track(title="Con soggetti", catalog={})
    db_session.add(row)
    db_session.commit()
    data = logged_client.get(f"/api/catalog/tracks/{row.id}").json()
    assert data["parties"]["label"] == ["Un Soggetto"]
    assert data["parties"]["collecting"] == ["Un Soggetto"]
    assert data["parties"]["distributor"] == []


def test_the_three_fields_point_at_their_register(logged_client, db_session):
    row = Track(title="Con campi", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    assert 'data-name-chooser="label" ' in page and 'data-source="label"' in page
    assert 'data-source="distributor"' in page
    assert 'data-source="collecting"' in page
    # L'ente non e' piu' uno fra quattro valori scritti nel codice.
    assert 'name="entity"' not in page
    assert "Nome ente, se Altro" not in page


def test_the_label_no_longer_comes_from_the_artist_register(logged_client, db_session):
    """Un'etichetta non e' un artista: la metteva fra gli artisti."""
    from pathlib import Path

    row = Track(title="Con etichetta", catalog={})
    db_session.add(row)
    db_session.commit()
    page = logged_client.get(f"/brani/{row.id}").text
    block = page.split('data-name-chooser="label"', 1)[1].split(">", 1)[0]
    assert 'data-source="label"' in block
    script = Path("app/static/catalog.js").read_text()
    assert "info.parties" in script


def test_the_distributor_is_saved_with_the_codes(logged_client, db_session, headers):
    row = Track(title="Con distributore", catalog={})
    db_session.add(row)
    db_session.commit()
    saved = logged_client.put(
        f"/api/catalog/tracks/{row.id}/codici",
        json={"codes": [], "distributor": "DistroKid"},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    catalog = logged_client.get(f"/api/catalog/tracks/{row.id}").json()["track"][
        "catalog"
    ]
    assert catalog["distributor"] == "DistroKid"


def test_an_entity_outside_the_register_is_still_accepted(
    logged_client, db_session, headers
):
    """L'elenco e' un aiuto, non un cancello."""
    row = Track(title="Ente libero", catalog={})
    db_session.add(row)
    db_session.commit()
    saved = logged_client.put(
        f"/api/catalog/tracks/{row.id}/depositi",
        json={
            "deposit": {"entity": "Ente Mai Visto"},
            "credits": [],
            "expected_revision": 0,
        },
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    db_session.expire_all()
    catalog = logged_client.get(f"/api/catalog/tracks/{row.id}").json()["track"][
        "catalog"
    ]
    assert catalog["deposit"]["entity"] == "Ente Mai Visto"


def test_the_navigation_has_the_three_registers(logged_client):
    page = logged_client.get("/").text
    for kind in ("etichette", "distributori", "enti"):
        assert f'href="/anagrafiche/{kind}"' in page, kind
