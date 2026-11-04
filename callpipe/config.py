"""All configuration comes from the environment. Secrets have no defaults here."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    app_dsn: str
    owner_dsn: str
    data_dir: Path
    secret_key_file: Path
    worker_lease_seconds: int = 60
    poll_seconds: float = 1.0
    crm_spacing_ms: int = 550  # the CRM allows 2 requests/second, keep just under it
    stt_max_attempts: int = 5
    crm_max_attempts: int = 10
    backoff_base_seconds: float = 2.0
    backoff_max_seconds: float = 60.0
    stt_provider: str = "auto"
    whisper_model: str = "large-v3-turbo"


def _dsn(user_var, password_var, default_user):
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ.get("POSTGRES_DB", "luron")
    user = os.environ.get(user_var, default_user)
    password = os.environ.get(password_var, "")
    return f"host={host} port={port} dbname={db} user={user} password={password}"


def load() -> Settings:
    return Settings(
        app_dsn=_dsn("APP_DB_USER", "APP_DB_PASSWORD", "luron_app"),
        owner_dsn=_dsn("POSTGRES_USER", "POSTGRES_PASSWORD", "luron_owner"),
        data_dir=Path(os.environ.get("DATA_DIR", ".")),
        secret_key_file=Path(os.environ.get("SECRET_KEY_FILE", "secrets/pii.key")),
        worker_lease_seconds=int(os.environ.get("WORKER_LEASE_SECONDS", "60")),
        poll_seconds=float(os.environ.get("WORKER_POLL_SECONDS", "1")),
        stt_max_attempts=int(os.environ.get("STT_MAX_ATTEMPTS", "5")),
        crm_max_attempts=int(os.environ.get("CRM_MAX_ATTEMPTS", "10")),
        backoff_base_seconds=float(os.environ.get("BACKOFF_BASE_SECONDS", "2")),
        backoff_max_seconds=float(os.environ.get("BACKOFF_MAX_SECONDS", "60")),
        stt_provider=os.environ.get("STT_PROVIDER", "auto"),
        whisper_model=os.environ.get("WHISPER_MODEL", "large-v3-turbo"),
    )
