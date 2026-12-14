"""Autenticazione e guardia brute-force (SIP-0006).

Il modello e' mono-utente: non c'e' RBAC e non serve. Quello che serve e'
impedire che chiunque arrivi alla porta possa pubblicare a nome dell'artista.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import cast

import redis
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditEvent, User
from app.services.redis_client import get_redis
from app.services.security import verify_password


@dataclass(frozen=True)
class LoginOutcome:
    user: User | None
    blocked: bool
    retry_after: int = 0

    @property
    def ok(self) -> bool:
        return self.user is not None


def _keys(email: str, ip: str) -> tuple[str, str]:
    # Due contatori distinti: per username e per IP. Solo per username, un
    # attacco da una botnet passa; solo per IP, un NAT condiviso blocca utenti
    # legittimi al primo vicino distratto.
    return f"login:user:{email.lower()}", f"login:ip:{ip}"


def _blocked_for(client: redis.Redis, keys: tuple[str, str]) -> int:
    """Secondi di blocco residui, 0 se non bloccato."""
    settings = get_settings()
    worst = 0
    for key in keys:
        # redis-py tipizza i metodi come sincroni o awaitable a seconda del
        # client: qui e' sempre sincrono, e il cast lo dichiara a mypy.
        raw = cast(str | None, client.get(key))
        if raw is None:
            continue
        if int(raw) >= settings.sp_login_max_attempts:
            ttl = cast(int, client.ttl(key))
            worst = max(worst, ttl if ttl > 0 else settings.sp_login_block_seconds)
    return worst


def _register_failure(client: redis.Redis, keys: tuple[str, str]) -> None:
    settings = get_settings()
    for key in keys:
        pipe = client.pipeline()
        pipe.incr(key)
        # La finestra parte dal primo tentativo e non si estende a ogni colpo:
        # rinnovare il TTL a ogni incremento renderebbe il blocco permanente
        # per chiunque continui a provare.
        pipe.expire(key, settings.sp_login_window_seconds, nx=True)
        count, _ = pipe.execute()

        if int(count) >= settings.sp_login_max_attempts:
            client.expire(key, settings.sp_login_block_seconds)


def _clear(client: redis.Redis, keys: tuple[str, str]) -> None:
    client.delete(*keys)


def authenticate(
    session: Session, email: str, password: str, ip: str
) -> LoginOutcome:
    """Verifica le credenziali applicando la guardia brute-force.

    Registra sempre un evento di audit: un accesso riuscito e uno fallito
    valgono entrambi come traccia (SIP-0015).
    """
    client = get_redis()
    keys = _keys(email, ip)

    retry_after = _blocked_for(client, keys)
    if retry_after:
        session.add(
            AuditEvent(kind="auth.blocked", subject=email, detail=f"ip={ip}")
        )
        session.commit()
        return LoginOutcome(user=None, blocked=True, retry_after=retry_after)

    user = session.query(User).filter(User.email == email.lower()).one_or_none()

    # La verifica gira anche senza utente, contro un hash fittizio: senza,
    # il tempo di risposta direbbe all'attaccante quali email esistono.
    password_hash = user.password_hash if user else _DUMMY_HASH
    valid = verify_password(password, password_hash)

    if user is None or not valid:
        _register_failure(client, keys)
        session.add(AuditEvent(kind="auth.failed", subject=email, detail=f"ip={ip}"))
        session.commit()
        return LoginOutcome(user=None, blocked=False)

    _clear(client, keys)
    session.add(AuditEvent(kind="auth.login", subject=email, detail=f"ip={ip}"))
    session.commit()
    return LoginOutcome(user=user, blocked=False)


# Hash valido di una password casuale, usato solo per pareggiare i tempi.
_DUMMY_HASH = "$2b$12$eImiTXuWVxfM37uY4JANjQ.ozvKmH.CqQGWNw4KLp2sQmZ5m8Yw2q"


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_ok(session_token: str | None, form_token: str | None) -> bool:
    if not session_token or not form_token:
        return False
    return secrets.compare_digest(session_token, form_token)
