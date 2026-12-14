"""Client Redis condiviso.

Redis qui serve solo per contatori a scadenza (guardia brute-force). La coda
Celery usa il proprio client.
"""

from __future__ import annotations

from functools import lru_cache

import redis

from app.config import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    settings = get_settings()
    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=1,  # db 0 e' della coda Celery
        decode_responses=True,
    )
