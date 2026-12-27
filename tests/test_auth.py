"""Autenticazione, guardia brute-force e protezione delle rotte (SIP-0006)."""

from __future__ import annotations

import json
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent, User
from app.services.auth import authenticate
from app.services.security import (
    PasswordTooLong,
    hash_password,
    verify_password,
)
from tests.conftest import TEST_EMAIL, TEST_PASSWORD, _csrf_from

# ── hashing ────────────────────────────────────────────────────────────────


def test_hash_and_verify_roundtrip():
    digest = hash_password("una password qualsiasi")

    assert digest != "una password qualsiasi"
    assert verify_password("una password qualsiasi", digest)
    assert not verify_password("un'altra password", digest)


def test_hash_rejects_password_over_bcrypt_limit():
    # bcrypt tronca oltre 72 byte: accettarla significherebbe che solo il
    # prefisso conta, e due password diverse aprirebbero lo stesso account.
    with pytest.raises(PasswordTooLong):
        hash_password("a" * 73)


def test_verify_rejects_malformed_hash():
    assert not verify_password("qualsiasi", "non-e-un-hash")


# ── autenticazione ─────────────────────────────────────────────────────────


def test_authenticate_accepts_valid_credentials(db_session: Session, user: User):
    outcome = authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.1")

    assert outcome.ok
    assert outcome.user is not None
    assert outcome.user.id == user.id


def test_authenticate_rejects_wrong_password(db_session: Session, user: User):
    outcome = authenticate(db_session, TEST_EMAIL, "sbagliata", "10.0.0.1")

    assert not outcome.ok
    assert not outcome.blocked


def test_authenticate_rejects_unknown_email(db_session: Session, user: User):
    outcome = authenticate(db_session, "nessuno@example.com", "x", "10.0.0.1")

    assert not outcome.ok


def test_failed_login_is_audited(db_session: Session, user: User):
    authenticate(db_session, TEST_EMAIL, "sbagliata", "10.0.0.1")

    kinds = [event.kind for event in db_session.query(AuditEvent).all()]
    assert "auth.failed" in kinds


def test_successful_login_is_audited(db_session: Session, user: User):
    authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.1")

    kinds = [event.kind for event in db_session.query(AuditEvent).all()]
    assert "auth.login" in kinds


# ── guardia brute-force ────────────────────────────────────────────────────


def test_blocks_after_max_attempts(db_session: Session, user: User):
    attempts = get_settings().sp_login_max_attempts

    for _ in range(attempts):
        authenticate(db_session, TEST_EMAIL, "sbagliata", "10.0.0.1")

    outcome = authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.1")

    # La password ora e' quella giusta: se passasse, il blocco non servirebbe
    # a niente contro un attacco che indovina all'ultimo tentativo.
    assert not outcome.ok
    assert outcome.blocked
    assert outcome.retry_after > 0


def test_successful_login_clears_the_counter(db_session: Session, user: User):
    for _ in range(get_settings().sp_login_max_attempts - 1):
        authenticate(db_session, TEST_EMAIL, "sbagliata", "10.0.0.1")

    assert authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.1").ok

    # Contatore azzerato: i tentativi falliti di prima non devono sommarsi a
    # quelli futuri e bloccare un utente legittimo.
    for _ in range(get_settings().sp_login_max_attempts - 1):
        authenticate(db_session, TEST_EMAIL, "sbagliata", "10.0.0.1")

    assert authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.1").ok


def test_block_is_per_ip_as_well(db_session: Session, user: User):
    attempts = get_settings().sp_login_max_attempts

    for index in range(attempts):
        # Username sempre diverso, stesso IP: senza contatore per IP, uno
        # scan di email da un solo host non verrebbe mai fermato.
        authenticate(db_session, f"utente{index}@example.com", "x", "10.0.0.9")

    outcome = authenticate(db_session, TEST_EMAIL, TEST_PASSWORD, "10.0.0.9")
    assert outcome.blocked


# ── protezione delle rotte ─────────────────────────────────────────────────


def test_public_home_and_index_files(client: TestClient, monkeypatch):
    base = "https://music.example/"
    monkeypatch.setattr(get_settings(), "sp_base_url", base)
    page = client.get("/", headers={"host": "other.example"}, follow_redirects=False)
    assert page.status_code == 200
    assert "Accesso solo su invito" in page.text
    assert 'href="/login"' in page.text
    assert f'rel="canonical" href="{base}"' in page.text
    assert 'name="description"' in page.text
    assert f'property="og:url" content="{base}"' in page.text
    structured = page.text.split('type="application/ld+json">')[1].split("</script>")[0]
    assert json.loads(structured)["url"] == base
    assert "other.example" not in page.text
    assert "no-store" in page.headers["cache-control"]
    robots = client.get("/robots.txt")
    assert robots.headers["content-type"].startswith("text/plain")
    assert "Disallow: /\nAllow: /$" in robots.text
    assert f"Sitemap: {base}sitemap.xml" in robots.text
    sitemap = client.get("/sitemap.xml")
    assert sitemap.headers["content-type"] == "application/xml"
    root = ElementTree.fromstring(sitemap.content)
    assert [loc.text for loc in root.findall(".//{*}loc")] == [base]


def test_dashboard_redirects_to_login_when_anonymous(client: TestClient):
    response = client.get("/?track=1", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_asset_api_returns_401_when_anonymous(client: TestClient):
    response = client.get("/api/assets/1")

    assert response.status_code == 401


def test_healthz_stays_public(client: TestClient):
    assert client.get("/healthz").status_code == 200


def test_dashboard_reachable_after_login(logged_client: TestClient):
    response = logged_client.get("/")

    assert response.status_code == 200
    assert TEST_EMAIL in response.text
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["x-robots-tag"] == "noindex"


def test_logout_clears_the_session(logged_client: TestClient):
    page = logged_client.get("/")
    token = _csrf_from(page.text)

    logged_client.post(
        "/logout", data={"csrf_token": token}, follow_redirects=False
    )

    home = logged_client.get("/", follow_redirects=False)
    assert TEST_EMAIL not in home.text
    assert "Accesso solo su invito" in home.text
    assert logged_client.get("/raccolte", follow_redirects=False).status_code == 303


# ── CSRF ───────────────────────────────────────────────────────────────────


def test_login_rejects_missing_csrf(client: TestClient, user: User):
    client.get("/login")
    response = client.post(
        "/login",
        data={
            "email": TEST_EMAIL,
            "password": TEST_PASSWORD,
            "csrf_token": "token-inventato",
        },
    )

    assert response.status_code == 403


def test_asset_delete_rejects_missing_csrf(logged_client: TestClient):
    response = logged_client.delete("/api/assets/1")

    assert response.status_code == 400


def test_asset_delete_rejects_wrong_csrf(logged_client: TestClient):
    response = logged_client.delete(
        "/api/assets/1", headers={"x-csrf-token": "token-inventato"}
    )

    assert response.status_code == 403


# ── redirect aperto ────────────────────────────────────────────────────────


def test_login_ignores_external_next(client: TestClient, user: User):
    page = client.get("/login?next=https://esempio-malevolo.test/phish")
    token = _csrf_from(page.text)

    response = client.post(
        "/login",
        data={
            "email": TEST_EMAIL,
            "password": TEST_PASSWORD,
            "csrf_token": token,
            "next": "https://esempio-malevolo.test/phish",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_login_ignores_protocol_relative_next(client: TestClient, user: User):
    page = client.get("/login")
    token = _csrf_from(page.text)

    response = client.post(
        "/login",
        data={
            "email": TEST_EMAIL,
            "password": TEST_PASSWORD,
            "csrf_token": token,
            "next": "//esempio-malevolo.test/phish",
        },
        follow_redirects=False,
    )

    assert response.headers["location"] == "/"
