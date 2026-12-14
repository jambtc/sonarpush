"""SIP-0054: un tetto alle richieste autenticate."""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.services import rate_limit


class FakeRedis:
    def __init__(self, broken: bool = False):
        self.values: dict[str, int] = {}
        self.broken = broken

    def pipeline(self):
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, store: FakeRedis):
        self.store = store
        self.key = None

    def incr(self, key):
        self.key = key

    def expire(self, key, seconds, nx=False):
        pass

    def execute(self):
        import redis as redis_module

        if self.store.broken:
            raise redis_module.RedisError("giù")
        self.store.values[self.key] = self.store.values.get(self.key, 0) + 1
        return [self.store.values[self.key], True]


# ── cosa conta ──────────────────────────────────────────────────────────────


def test_pages_and_static_files_do_not_count():
    """Contarli renderebbe il tetto una misura delle immagini in pagina."""
    for path in ("/", "/brani/1", "/static/app.css", "/artisti"):
        assert rate_limit.counts(path) is False, path


def test_the_health_check_does_not_count():
    """Vive su /healthz, fuori da /api/: un tetto che lo blocca nasconde lo stato."""
    assert rate_limit.counts("/healthz") is False


def test_api_calls_count():
    assert rate_limit.counts("/api/catalog/tracks/1") is True


def test_a_job_request_is_recognised():
    assert rate_limit.is_job_request("POST", "/api/catalog/media/1/stems") is True
    assert rate_limit.is_job_request("POST", "/api/catalog/tracks/1/testo") is True


def test_a_read_is_not_a_job_request():
    assert rate_limit.is_job_request("GET", "/api/catalog/media/1/stems") is False
    assert rate_limit.is_job_request("POST", "/api/catalog/tracks/1/crediti") is False


# ── il tetto ────────────────────────────────────────────────────────────────


@pytest.fixture
def limits(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_rate_limit_per_minute", 3)
    monkeypatch.setattr(settings, "sp_job_rate_limit_per_minute", 1)
    return settings


def test_under_the_ceiling_requests_pass(limits):
    client = FakeRedis()
    for _ in range(3):
        allowed, _, _ = rate_limit.check(client, "s:uno", job=False)
        assert allowed


def test_over_the_ceiling_it_says_when_to_retry(limits):
    client = FakeRedis()
    for _ in range(3):
        rate_limit.check(client, "s:uno", job=False)
    allowed, retry_after, first = rate_limit.check(client, "s:uno", job=False)
    assert allowed is False
    assert 1 <= retry_after <= 60
    assert first is True


def test_the_job_ceiling_is_tighter(limits):
    client = FakeRedis()
    assert rate_limit.check(client, "s:uno", job=True)[0] is True
    assert rate_limit.check(client, "s:uno", job=True)[0] is False


def test_a_normal_request_does_not_eat_the_job_ceiling(limits):
    client = FakeRedis()
    rate_limit.check(client, "s:uno", job=False)
    rate_limit.check(client, "s:uno", job=False)
    assert rate_limit.check(client, "s:uno", job=True)[0] is True


def test_two_sessions_have_their_own_ceiling(limits):
    client = FakeRedis()
    for _ in range(4):
        rate_limit.check(client, "s:uno", job=False)
    assert rate_limit.check(client, "s:due", job=False)[0] is True


def test_the_excess_is_recorded_once_per_window(limits):
    client = FakeRedis()
    for _ in range(3):
        rate_limit.check(client, "s:uno", job=False)
    assert rate_limit.check(client, "s:uno", job=False)[2] is True
    assert rate_limit.check(client, "s:uno", job=False)[2] is False
    assert rate_limit.check(client, "s:uno", job=False)[2] is False


def test_at_zero_nothing_applies(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_rate_limit_per_minute", 0)
    client = FakeRedis()
    for _ in range(50):
        assert rate_limit.check(client, "s:uno", job=False)[0] is True


def test_without_redis_requests_pass(limits):
    """Un tetto che fallisce chiuso trasforma un guasto in un guasto totale."""
    assert rate_limit.check(None, "s:uno", job=False)[0] is True
    for _ in range(10):
        assert rate_limit.check(FakeRedis(broken=True), "s:uno", job=False)[0] is True


# ── identita' ───────────────────────────────────────────────────────────────


def test_the_session_identifies_when_there_is_one():
    assert rate_limit.identity_of("abc", "10.0.0.1") == "s:abc"


def test_without_a_session_the_address_identifies():
    assert rate_limit.identity_of(None, "10.0.0.1") == "ip:10.0.0.1"


def test_without_either_it_still_returns_something():
    assert rate_limit.identity_of(None, None)


# ── dal vivo ────────────────────────────────────────────────────────────────


def test_the_ceiling_answers_429(logged_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_rate_limit_per_minute", 2)
    seen = set()
    for _ in range(6):
        got = logged_client.get("/api/catalog/eq-presets")
        seen.add(got.status_code)
        if got.status_code == 429:
            assert got.headers.get("Retry-After")
            break
    assert 429 in seen, seen


def test_pages_keep_working_at_the_ceiling(logged_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_rate_limit_per_minute", 1)
    for _ in range(5):
        logged_client.get("/api/catalog/eq-presets")
    assert logged_client.get("/").status_code == 200
