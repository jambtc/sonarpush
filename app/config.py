"""Configurazione applicativa, interamente derivata da .env (SIP-0003)."""

from functools import lru_cache
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True,
    )

    # Applicazione
    sp_env: str = "dev"
    sp_debug: bool = True
    sp_musicfetch_token: str = Field(default="", repr=False)
    sp_base_url: str = "http://localhost:30210"
    sp_secret_key: str = "change-me-secret-key"
    tz: str = "Europe/Rome"

    @model_validator(mode="after")
    def valid_production_base_url(self):
        if self.sp_env.strip().lower() not in {"prod", "production"}:
            return self
        message = "SP_BASE_URL must be a public HTTPS origin in production"
        try:
            url = urlsplit(self.sp_base_url)
            host = (url.hostname or "").rstrip(".").lower()
            if (
                url.scheme != "https"
                or not host
                or "." not in host
                or host == "localhost"
                or host.endswith((".localhost", ".local"))
                or url.username is not None
                or url.password is not None
                or url.path not in {"", "/"}
                or url.query
                or url.fragment
                or url.port not in {None, 443}
                or any(c.isspace() or ord(c) == 92 for c in self.sp_base_url)
            ):
                raise ValueError(message)
            try:
                address = ip_address(host)
            except ValueError:
                pass
            else:
                if not address.is_global:
                    raise ValueError(message)
        except ValueError:
            raise ValueError(message) from None
        return self

    # Database
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "sonarpush"
    db_user: str = "sp_user"
    db_password: str = "secret"
    db_name_test: str = "sonarpush_test"

    # Redis
    redis_host: str = "redis"
    redis_port: int = 6379

    # Vault (SIP-0005)
    sp_vault_path: str = "/vault"
    sp_vault_max_upload_mb: int = 512
    sp_vault_ttl_hours: int = 24
    sp_vault_delete_on_complete: bool = True
    sp_vault_shred_passes: int = 1
    sp_vault_sweep_minutes: int = 15

    sp_render_timeout_sec: int = Field(default=600, ge=30, le=3600)
    sp_generation_heartbeat_sec: int = Field(default=15, ge=5, le=60)
    # 300 e non 120 (SIP-0074): l'analisi dello stile misura 93 secondi su un
    # master di due minuti, e con il contratto precedente bastava perdere due
    # battiti perche' `recover` revocasse un lavoro che stava riuscendo.
    sp_generation_lease_sec: int = Field(default=300, ge=15, le=600)

    @model_validator(mode="after")
    def valid_generation_lease(self):
        if self.sp_generation_lease_sec < 3 * self.sp_generation_heartbeat_sec:
            raise ValueError("generation lease must cover at least three heartbeats")
        return self

    # Archivio persistente (SIP-0022), separato dal vault effimero.
    sp_track_archive_path: str = "/track-archive"
    sp_track_master_max_upload_mb: int = Field(default=512, ge=1, le=2048)
    sp_track_archive_max_gb: int = Field(default=100, ge=1, le=100000)
    sp_track_archive_backup_notice: str = "Retention backup da configurare dal gestore."
    sp_distribution_package_ttl_hours: int = Field(default=24, ge=1, le=72)

    # Analisi e normalizzazione master (SIP-0024). Profilo Spotify unico.
    sp_master_loudness_target_lufs: float = Field(default=-14.0, ge=-20, le=-8)
    sp_master_true_peak_ceiling_db: float = Field(default=-1.0, ge=-3, le=0)
    sp_master_loudness_tolerance_lufs: float = Field(default=1.0, ge=0.1, le=3)

    # Ricostruzione stile locale su CPU (SIP-0063). Nessun audio o descrittore
    # lascia il server; i brani anormalmente lunghi vengono analizzati solo
    # nella finestra iniziale per mantenere un tetto certo a RAM e CPU.
    sp_music_analysis_enabled: bool = True
    sp_music_analysis_bpm_range_min: int = Field(default=40, ge=30, le=120)
    sp_music_analysis_bpm_range_max: int = Field(default=240, ge=120, le=300)
    sp_music_analysis_timeout_sec: int = Field(default=1200, ge=60, le=3600)
    sp_music_analysis_max_duration_sec: int = Field(default=600, ge=60, le=1800)
    sp_music_analysis_deep_enabled: bool = True
    sp_music_analysis_deep_timeout_sec: int = Field(default=900, ge=60, le=1800)
    sp_music_analysis_sample_seconds: int = Field(default=45, ge=15, le=120)
    sp_music_prompt_max_tokens: int = Field(default=400, ge=100, le=1000)
    sp_music_analysis_min_confidence: float = Field(default=0.6, ge=0, le=1)

    # Masterizzazione di riferimento (SIP-0025). Il brano di riferimento vive
    # solo nel vault effimero: mai nell'archivio, mai in un pacchetto di
    # consegna. Spenta di default.
    sp_mastering_enabled: bool = False
    sp_mastering_reference_max_mb: int = Field(default=100, ge=10, le=512)

    # SIP-0069: audio-to-MIDI locale, abilitato per default e con limiti CPU.
    sp_midi_enabled: bool = True
    sp_midi_timeout_sec: int = Field(default=1800, ge=60, le=7200)
    sp_midi_max_duration_sec: int = Field(default=600, ge=10, le=1800)
    sp_midi_ttl_hours: int = Field(default=24, ge=1, le=72)

    # Separazione stem locale su CPU (SIP-0028). Misurato sul worker reale:
    # ~4x la durata del brano su 2 CPU, non l'"1.5x" dichiarato a monte da
    # Demucs — il default riflette il caso peggiore osservato, con margine.
    sp_stems_enabled: bool = False
    sp_stems_timeout_sec: int = Field(default=3600, ge=300, le=7200)
    sp_stems_model_path: str = "/model-cache/htdemucs"

    # Copia MP3 taggata (SIP-0034): derivato per ascolto e condivisione, mai
    # un file di consegna. Il default ID3 e' 2.3 e non 2.4 perche' e' la
    # variante piu' diffusa fra i lettori; la scelta resta esposta perche' la
    # decide la prova su lettori reali, non un'affermazione a priori.
    sp_mp3_export_bitrate_kbps: int = Field(default=320, ge=192, le=320)
    sp_mp3_export_ttl_hours: int = Field(default=24, ge=1, le=72)
    sp_mp3_export_id3_version: Literal[3, 4] = 3
    sp_mp3_export_cover_max_px: Literal[256, 512, 1000] = 512

    @field_validator(
        "sp_mp3_export_id3_version", "sp_mp3_export_cover_max_px", mode="before"
    )
    @classmethod
    def parse_mp3_export_number(cls, value: object) -> object:
        # Environment values are strings, which numeric Literal fields reject.
        # Only exact documented forms are converted; Literal still validates.
        if isinstance(value, str) and value in {"3", "4", "256", "512", "1000"}:
            return int(value)
        return value

    # Equalizzatore grafico a preset (SIP-0030): catena DSP fissa, nessun
    # riferimento richiesto. Riusa il profilo loudness/true-peak di SIP-0024.
    sp_eq_mastering_enabled: bool = False

    # Agenti AI (SIP-0007)
    sp_llm_enabled: bool = True
    sp_llm_provider: str = "ollama"
    sp_llm_endpoint: str = "http://ollama:11434/api/generate"
    sp_llm_model: str = "llama3.2:3b"
    sp_llm_analysis_model: str = ""
    sp_llm_timeout_ms: int = 120_000
    sp_llm_api_key: str = ""

    # Copertine (SIP-0008). Volume persistente, distinto dal vault.
    sp_artwork_path: str = "/artwork"
    sp_artwork_max_upload_mb: int = 20

    # Generazione contenuti (SIP-0008): resta il solo testo, la clip verticale
    # e' uscita dal prodotto con SIP-0042.
    # Quante proposte di hook/caption generare per piattaforma. Si chiamava
    # sp_clip_variants, ma non ha mai riguardato il video: conta i testi.
    sp_content_variants: int = 1
    sp_content_language: str = "italiano"

    # Minivideo promozionale deterministico locale (SIP-0060).
    sp_promo_video_duration_sec: int = Field(default=15, ge=6, le=15)
    sp_promo_video_resolution: Literal["720x1280", "1080x1920"] = "1080x1920"

    # Link di destinazione usato nei contenuti generati. Le credenziali della
    # Web API sono state rimosse con la chiusura di SIP-0011: nessun codice
    # interroga piu' Spotify.
    sp_smartlink_url: str = ""

    # Scheduling (SIP-0013)
    sp_scheduler_enabled: bool = True
    sp_worker_concurrency: int = 2
    sp_job_catchup_hours: int = 24

    # Audit (SIP-0015)
    # Solo eventi sensibili, dodici mesi (SIP-0087).
    sp_audit_retention_months: int = 12

    # Sicurezza (SIP-0006)
    sp_admin_email: str = "admin@example.com"
    sp_admin_password: str = "change-me-admin-password"
    # Tetto alle richieste (SIP-0054): 0 disattiva.
    sp_rate_limit_per_minute: int = 240
    sp_job_rate_limit_per_minute: int = 12
    # Righe di audit rimosse a ogni passaggio (SIP-0055).
    sp_audit_purge_batch: int = 5000
    sp_login_max_attempts: int = 8
    sp_login_window_seconds: int = 900
    sp_login_block_seconds: int = 900
    sp_session_cookie_name: str = "sonarpush_session"
    sp_session_max_age_seconds: int = 86_400
    # None = deriva da SP_ENV. Impostare esplicitamente solo per forzare.
    sp_session_https_only: bool | None = None

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def test_database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name_test}"
        )

    @property
    def admin_database_url(self) -> str:
        """Connessione al database `postgres`, per creare quello dei test."""
        return (
            f"postgresql+psycopg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/postgres"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/0"

    @property
    def analysis_model(self) -> str:
        return self.sp_llm_analysis_model or self.sp_llm_model


    @property
    def session_https_only(self) -> bool:
        """In produzione il cookie di sessione va solo su HTTPS.

        Il default derivato evita l'errore piu' probabile: dimenticare il flag
        e servire in chiaro il cookie che controlla i canali social.
        """
        if self.sp_session_https_only is not None:
            return self.sp_session_https_only
        return self.sp_env == "prod"

    @property
    def worker_task_time_limit_sec(self) -> int:
        """Tetto Celery per un task, dedotto dal lavoro piu' lungo previsto.

        Il limite duro di Celery uccide il processo con SIGKILL e vince su
        qualsiasi timeout del sottoprocesso: se resta tarato sul solo render
        (SIP-0013), la separazione stem muore a meta' pur avendo un timeout
        proprio molto piu' alto. Va quindi calcolato sul massimo dichiarato,
        non su un singolo tipo di lavoro.

        Non e' la rete di sicurezza per i job piantati: quelli li raccoglie la
        scadenza del lease, che resta di pochi minuti.
        """
        return max(
            self.sp_render_timeout_sec,
            self.sp_stems_timeout_sec,
            self.sp_midi_timeout_sec,
            self.sp_music_analysis_timeout_sec,
        ) + 180


@lru_cache
def get_settings() -> Settings:
    return Settings()
