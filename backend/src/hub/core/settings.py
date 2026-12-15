"""Application settings, read from environment variables and the repo-root .env file.

The database can be given either as DATABASE_URL or as POSTGRES_USER / POSTGRES_PASSWORD /
POSTGRES_HOST / POSTGRES_PORT / POSTGRES_DB. DATABASE_URL wins when both are set. Any driver
suffix in DATABASE_URL (e.g. "postgresql+asyncpg://") is ignored; each consumer gets the
URL form it needs from the properties below.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Works whether commands run from the repo root or from backend/.
_ENV_FILES = (".env", "../.env")

# backend/src/hub/core/settings.py -> repo root. Relative DATA_DIR values are resolved here.
_REPO_ROOT = Path(__file__).resolve().parents[4]

_SCHEME = re.compile(r"^postgres(?:ql)?(?:\+\w+)?://")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILES, extra="ignore")

    environment: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    log_json: bool = False

    database_url: SecretStr | None = None
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str | None = None

    data_dir: Path = Path("data")

    # arXiv access. The contact address goes in the User-Agent, as arXiv asks of automated
    # clients; ingestion refuses to run without it. The 3-second interval is arXiv's limit.
    arxiv_contact_email: str | None = None
    arxiv_min_interval_seconds: float = 3.0
    arxiv_max_attempts: int = 5
    arxiv_timeout_seconds: float = 60.0
    # Comma-separated arXiv categories to follow, e.g. "cs.LG,cs.AI".
    arxiv_categories: str = "cs.LG,cs.AI,cs.CV,cs.MA"
    # PDFs: download them at all, how many per run (None = all), and the size cap.
    ingest_pdfs: bool = True
    pdf_download_limit: int | None = None
    pdf_max_bytes: int = 100 * 1024 * 1024

    # Phase 3 (AI).
    anthropic_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _require_database(self) -> "Settings":
        if self.database_url is not None and not self.database_url.get_secret_value():
            self.database_url = None  # an empty DATABASE_URL= means "use the parts"
        if self.database_url is None and not (self.postgres_user and self.postgres_db):
            raise ValueError(
                "Set DATABASE_URL, or POSTGRES_USER and POSTGRES_DB (plus password/host/port)."
            )
        if not self.data_dir.is_absolute():
            # Same folder whether commands run from the repo root or from backend/.
            self.data_dir = _REPO_ROOT / self.data_dir
        return self

    @property
    def arxiv_category_list(self) -> tuple[str, ...]:
        return tuple(c.strip() for c in self.arxiv_categories.split(",") if c.strip())

    @property
    def _base_url(self) -> str:
        """postgresql://user:pass@host:port/db with no driver suffix."""
        if self.database_url is not None:
            return _SCHEME.sub("postgresql://", self.database_url.get_secret_value())
        password = self.postgres_password.get_secret_value() if self.postgres_password else ""
        auth = quote(self.postgres_user or "", safe="")
        if password:
            auth += ":" + quote(password, safe="")
        return f"postgresql://{auth}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def sqlalchemy_async_url(self) -> str:
        """For the API and repositories (SQLAlchemy + asyncpg)."""
        return self._base_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    @property
    def sqlalchemy_sync_url(self) -> str:
        """For Alembic migrations (SQLAlchemy + psycopg 3)."""
        return self._base_url.replace("postgresql://", "postgresql+psycopg://", 1)

    @property
    def libpq_url(self) -> str:
        """Plain libpq URL, for procrastinate's psycopg connector."""
        return self._base_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
