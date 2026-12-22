"""Celery app e schedule periodico (SIP-0013)."""

from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "sonarpush",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    timezone=settings.tz,
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=settings.sp_worker_concurrency,
    task_track_started=True,
    task_time_limit=settings.worker_task_time_limit_sec,
)

if settings.sp_scheduler_enabled:
    celery_app.conf.beat_schedule = {
        # Rete di sicurezza del vault: gli asset scaduti spariscono anche se
        # il job che doveva consumarli e' morto senza chiudere.
        "vault-sweep": {
            "task": "app.workers.tasks.sweep_vault",
            "schedule": settings.sp_vault_sweep_minutes * 60,
        },
        # Una volta al giorno, non all'avvio: un riavvio non e' il momento per
        # cancellare dati, e riavvii ravvicinati ripeterebbero il lavoro.
        "audit-purge": {
            "task": "app.workers.tasks.purge_audit",
            "schedule": 24 * 60 * 60,
        },
    }

# Outbox delivery is part of manual generation too, independent of social scheduling.
celery_app.conf.beat_schedule = {
    **celery_app.conf.beat_schedule,
    "generation-outbox": {
        "task": "app.workers.tasks.dispatch_generation",
        "schedule": 5.0,
    },
    # Elenco e playlist suonano la copia MP3: deve esserci prima del play.
    "listening-copies": {
        "task": "app.workers.tasks.prepare_listening_copies",
        "schedule": 60.0,
    },
}
