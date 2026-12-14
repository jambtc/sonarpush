"""Fixture condivise.

I test che toccano il database usano un database dedicato, creato al volo se
non esiste. Ogni test gira dentro una transazione che viene annullata alla
fine: creare e distruggere lo schema a ogni test renderebbe la suite
inutilizzabile.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import Base, get_session
from app.main import app
from app.models import User
from app.services.redis_client import get_redis
from app.services.security import hash_password

TEST_PASSWORD = "test-password-1234"
TEST_EMAIL = "tester@example.com"


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    settings = get_settings()

    admin = create_engine(settings.admin_database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": settings.db_name_test},
        ).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{settings.db_name_test}"'))
    admin.dispose()

    engine = create_engine(settings.test_database_url)
    # drop prima di create: `create_all` aggiunge le tabelle mancanti ma non
    # altera quelle esistenti, quindi un database di test rimasto da un giro
    # precedente conserverebbe lo schema vecchio e i test fallirebbero su
    # colonne inesistenti invece che sul comportamento.
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    connection = db_engine.connect()
    transaction = connection.begin()
    session = sessionmaker(bind=connection, expire_on_commit=False)()

    yield session

    session.close()
    # Rollback anche dei commit fatti dentro il test: sono annidati in questa
    # transazione esterna e non toccano mai il database per davvero.
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def clean_redis() -> Iterator[None]:
    """Azzera i contatori di login fra un test e l'altro.

    Senza, il primo test che esaurisce i tentativi bloccherebbe i successivi.
    """
    client = get_redis()
    client.flushdb()
    yield
    client.flushdb()


@pytest.fixture
def user(db_session: Session) -> User:
    account = User(email=TEST_EMAIL, password_hash=hash_password(TEST_PASSWORD))
    db_session.add(account)
    db_session.commit()
    return account


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    app.dependency_overrides[get_session] = lambda: db_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def logged_client(client: TestClient, user: User) -> TestClient:
    page = client.get("/login")
    token = _csrf_from(page.text)
    response = client.post(
        "/login",
        data={
            "email": TEST_EMAIL,
            "password": TEST_PASSWORD,
            "csrf_token": token,
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return client


def _csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]
