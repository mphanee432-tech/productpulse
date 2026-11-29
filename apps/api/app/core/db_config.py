"""Environment-driven Supabase & PostgreSQL configuration with SecretStr protection."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_API_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = DEFAULT_API_DIR / ".env"
_USE_DEFAULT_ENV_FILE: Any = object()


class DatabaseConfigError(ValueError):
    """Raised when required Supabase/PostgreSQL configuration is missing or invalid."""


class DatabaseSettings(BaseSettings):
    """Validated Supabase and PostgreSQL connection settings.

    Uses `SecretStr` for connection strings and API keys so credentials are
    automatically redacted in `repr()`, logs, and error messages.
    """

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    supabase_url: str | None = Field(default=None, alias="SUPABASE_URL")
    supabase_publishable_key: SecretStr | None = Field(
        default=None,
        alias="SUPABASE_PUBLISHABLE_KEY",
    )
    database_url: SecretStr = Field(alias="DATABASE_URL")
    checkpoint_database_url: SecretStr = Field(alias="CHECKPOINT_DATABASE_URL")

    @model_validator(mode="after")
    def validate_urls(self) -> DatabaseSettings:
        """Validate PostgreSQL connection URLs without exposing credentials."""
        for field_name, secret_url in (
            ("DATABASE_URL", self.database_url),
            ("CHECKPOINT_DATABASE_URL", self.checkpoint_database_url),
        ):
            raw = secret_url.get_secret_value().strip()
            if not raw:
                raise ValueError(f"{field_name} must be a non-empty PostgreSQL connection URL.")
            parsed = urlparse(raw)
            if parsed.scheme not in {"postgresql", "postgres", "postgresql+psycopg"}:
                raise ValueError(
                    f"{field_name} must use a PostgreSQL scheme (postgresql:// or postgres://)."
                )
            if not parsed.hostname:
                raise ValueError(f"{field_name} must include a valid database hostname.")

        if self.supabase_url is not None:
            cleaned = self.supabase_url.strip().rstrip("/")
            if cleaned:
                parsed_sb = urlparse(cleaned)
                if parsed_sb.scheme != "https" or not parsed_sb.hostname:
                    raise ValueError("SUPABASE_URL must be a valid https:// URL.")
                self.supabase_url = cleaned
            else:
                self.supabase_url = None

        return self

    def safe_summary(self) -> dict[str, Any]:
        """Return a credential-free summary safe for diagnostics and logs."""
        db_parsed = urlparse(self.database_url.get_secret_value().strip())
        cp_parsed = urlparse(self.checkpoint_database_url.get_secret_value().strip())
        return {
            "supabase_url_configured": bool(self.supabase_url),
            "supabase_publishable_key_configured": bool(
                self.supabase_publishable_key
                and self.supabase_publishable_key.get_secret_value().strip()
            ),
            "database_host": db_parsed.hostname,
            "database_port": db_parsed.port,
            "checkpoint_host": cp_parsed.hostname,
            "checkpoint_port": cp_parsed.port,
        }


def load_database_settings(
    *,
    env_file: str | Path | None = _USE_DEFAULT_ENV_FILE,
    overrides: dict[str, Any] | None = None,
) -> DatabaseSettings:
    """Load and validate database settings, raising DatabaseConfigError on failure."""
    kwargs: dict[str, Any] = {}
    if env_file is not _USE_DEFAULT_ENV_FILE:
        kwargs["_env_file"] = str(env_file) if env_file is not None else None
    if overrides:
        kwargs.update(overrides)
    try:
        return DatabaseSettings(**kwargs)
    except ValidationError as exc:
        messages = [
            f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise DatabaseConfigError("; ".join(messages)) from exc
