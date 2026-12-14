"""Tetto alle richieste autenticate (SIP-0054).

La guardia di SIP-0006 copre `/login`: serve a impedire di indovinare una
password. Questo copre il resto, e protegge una risorsa diversa — il tempo di
calcolo, che su questa installazione e' il vincolo vero (SIP-0042).
"""

from __future__ import annotations

import time

import redis

from app.config import get_settings

# Le richieste che accodano un lavoro al worker si riconoscono dal verbo
# finale del percorso: un elenco scritto a mano invecchia al primo endpoint
# nuovo, e nessuno se ne accorge finche' non costa.
JOB_VERBS = (
    "/stems",
    "/eq-master",
    "/master",
    "/normalize",
    "/remaster-container",
    "/adapt-cover",
    "/mp3",
    "/testo",
    "/loudness",
)


def is_job_request(method: str, path: str) -> bool:
    if method.upper() != "POST" or not path.startswith("/api/"):
        return False
    return any(path.endswith(verb) for verb in JOB_VERBS)


def counts(path: str) -> bool:
    """Solo le chiamate API consumano il tetto.

    Pagine e file statici sono serviti dal gateway e non impegnano il worker:
    contarli renderebbe il tetto una misura del numero di immagini in una
    pagina. Il controllo di salute vive su `/healthz`, fuori da `/api/`, e per
    questo non conta gia' da qui: un tetto che lo blocca rende il servizio
    irraggiungibile proprio quando lo si sta guardando.
    """
    return path.startswith("/api/")


def _window(seconds: int = 60) -> int:
    return int(time.time()) // seconds


def check(
    client: redis.Redis | None, identity: str, job: bool
) -> tuple[bool, int, bool]:
    """(consentito, secondi di attesa, primo superamento della finestra).

    Senza Redis il tetto non si applica: un tetto che fallisce chiuso
    trasformerebbe un guasto del contatore in un guasto totale (SIP-0054).
    """
    settings = get_settings()
    limit = (
        settings.sp_job_rate_limit_per_minute
        if job
        else settings.sp_rate_limit_per_minute
    )
    if client is None or limit <= 0:
        return True, 0, False

    window = _window()
    key = f"rate:{'job' if job else 'any'}:{identity}:{window}"
    try:
        pipe = client.pipeline()
        pipe.incr(key)
        pipe.expire(key, 120, nx=True)
        used, _ = pipe.execute()
    except redis.RedisError:
        return True, 0, False

    used = int(used)
    if used <= limit:
        return True, 0, False
    retry_after = 60 - (int(time.time()) % 60)
    # Il superamento si registra una volta per finestra: uno script in ciclo
    # riempirebbe l'audit piu' di quanto lo riempirebbe l'attacco.
    return False, max(1, retry_after), used == limit + 1


def identity_of(session_id: str | None, client_host: str | None) -> str:
    """Per sessione quando c'e', per indirizzo quando non c'e'."""
    if session_id:
        return f"s:{session_id}"
    return f"ip:{client_host or 'ignoto'}"


def redis_or_none() -> redis.Redis | None:
    from app.services.redis_client import get_redis

    try:
        return get_redis()
    except Exception:
        return None
