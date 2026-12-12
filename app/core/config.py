"""Application settings, read from environment variables (and a local .env)."""

from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["debug", "info", "warning", "error", "critical"]


class Settings(BaseSettings):
    APP_NAME: str = "fastapi-production-template"
    APP_VERSION: str = "1.0.0"
    # Free-form label ("production", "staging", ...) reported by /healthz.
    ENVIRONMENT: str = "production"
    # Path prefix when a reverse proxy serves the app under e.g. /api.
    ROOT_PATH: str = ""
    # Validated: a typo such as "verbose" stops the startup with a clear error
    # instead of silently falling back to INFO.
    LOG_LEVEL: LogLevel = "info"

    # A plain comma-separated string instead of list[str]: pydantic-settings
    # expects JSON for list fields, which is awkward to write in a .env file.
    # Empty means no browser origin is allowed (see `cors_origins`).
    ALLOWED_ORIGINS: str = ""

    # The defaults favour "works on first run". Read the README section
    # "Security notes" before exposing the service.
    ENABLE_DOCS: bool = True
    ENABLE_METRICS: bool = True
    # Browsers cache HSTS and then refuse plain HTTP, so it is opt-in and only
    # makes sense when the service is reached over HTTPS.
    ENABLE_HSTS: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # The same .env also carries deployment-only keys (HOST_PORT,
        # DOCKER_CPUS, ...) that the application must simply ignore.
        extra="ignore",
    )

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        # "INFO" and " info " are fine; anything else is rejected by the Literal.
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]


# Created once at import time, so the environment must be final before
# `app.core.config` is first imported (tests/conftest.py relies on this).
# Tests that need a different configuration build their own Settings and pass
# it to create_app() instead.
settings = Settings()
