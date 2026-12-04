import re
from typing import List, Optional

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _swap_scheme(url: str, driver: str) -> str:
    """Force a Postgres URL onto the given SQLAlchemy driver, e.g. 'asyncpg' or 'psycopg2'."""
    rest = url.split("://", 1)[-1]
    return f"postgresql+{driver}://{rest}"


def clean_asyncpg_url(url: str) -> str:
    """Normalize any Postgres URL (Neon, Render, local) for SQLAlchemy + asyncpg."""
    if not isinstance(url, str):
        return url
    url = _swap_scheme(url, "asyncpg")
    # asyncpg uses `ssl=` instead of libpq's `sslmode=` and rejects `channel_binding`.
    url = url.replace("sslmode=", "ssl=")
    url = re.sub(r"([?&])channel_binding=[^&]*&?", r"\1", url)
    return url.rstrip("?&")


def clean_psycopg2_url(url: str) -> str:
    """Normalize a Postgres URL for the sync psycopg2 driver (used by Alembic)."""
    if not isinstance(url, str):
        return url
    url = _swap_scheme(url, "psycopg2")
    if "ssl=" in url and "sslmode=" not in url:
        url = url.replace("ssl=", "sslmode=")
    return url


class Settings(BaseSettings):
    PROJECT_NAME: str = "GTM Automated Workflow"
    LOG_LEVEL: str = "INFO"

    # Database
    DATABASE_URL: str
    DATABASE_URL_SYNC: Optional[str] = None

    # External APIs
    JINA_API_KEY: str
    GEMINI_API_KEY: str
    GEMINI_MODEL: str = "gemini-2.5-flash"

    # Outbound integrations
    ZAPIER_WEBHOOK_URL: Optional[str] = ""
    CRM_WEBHOOK_URL: Optional[str] = ""

    # Email (SMTP send + IMAP reply detection)
    GMAIL_USER: Optional[str] = ""
    GMAIL_APP_PASSWORD: Optional[str] = ""
    IMAP_HOST: str = "imap.gmail.com"
    IMAP_PORT: int = 993
    IMAP_USER: Optional[str] = ""
    IMAP_PASSWORD: Optional[str] = ""
    REPLY_POLL_INTERVAL_MINUTES: int = 5

    # Background jobs
    CELERY_BROKER_URL: str = "redis://redis:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/0"

    # API hardening
    CORS_ORIGINS: List[str] = ["*"]
    ENRICH_RATE_LIMIT: str = "10/minute"

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _normalize_async_url(cls, v: str) -> str:
        return clean_asyncpg_url(v)

    @model_validator(mode="after")
    def _derive_sync_url(self) -> "Settings":
        # Alembic needs a sync driver; derive it from DATABASE_URL unless set explicitly.
        self.DATABASE_URL_SYNC = clean_psycopg2_url(self.DATABASE_URL_SYNC or self.DATABASE_URL)
        return self

    @property
    def smtp_configured(self) -> bool:
        return bool(self.GMAIL_USER and self.GMAIL_APP_PASSWORD)

    @property
    def imap_configured(self) -> bool:
        return bool(self.IMAP_USER and self.IMAP_PASSWORD)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
