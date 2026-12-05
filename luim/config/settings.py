"""Flat, backward-compatible view of the loaded configuration.

The full config lives in :class:`luim.config.schema.AppConfig` and is loaded
by :mod:`luim.config.loader` (YAML + profile + env). ``Settings`` keeps the
original flat fields so existing callers (DB session, migrations, storage,
healthcheck) keep working. The full config is available as ``settings.config``.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

if TYPE_CHECKING:
    from luim.config.schema import AppConfig


class Settings(BaseModel):
    """Core connection and app settings (flat view).

    Can be built directly (tests do ``Settings(storage_path=...)``) or from a
    loaded :class:`AppConfig` via :meth:`from_config`.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    database_url: str = Field(
        default="postgresql://ddi_ai:ddi_ai_dev_password@127.0.0.1:15432/ddi_ai", repr=False
    )
    redis_url: str = Field(default="redis://127.0.0.1:6380/0", repr=False)
    storage_backend: Literal["local", "s3"] = "local"
    storage_path: Path = Path("./storage")
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key: SecretStr | None = Field(default=None, repr=False)
    s3_secret_key: SecretStr | None = Field(default=None, repr=False)
    log_level: str = "INFO"
    environment: str = "development"
    # Full config when built by get_settings(); None for hand-built instances.
    config: Any = Field(default=None, repr=False, exclude=True)

    @classmethod
    def from_config(cls, config: AppConfig) -> Settings:
        return cls(
            database_url=config.database.url,
            redis_url=config.redis.url,
            storage_backend=config.storage.backend,
            storage_path=config.storage.path,
            s3_endpoint=config.storage.s3.endpoint,
            s3_bucket=config.storage.s3.bucket,
            s3_region=config.storage.s3.region,
            s3_access_key=config.secrets.s3_access_key,
            s3_secret_key=config.secrets.s3_secret_key,
            log_level=config.app.log_level,
            environment=config.app.environment,
            config=config,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings derived from the loaded configuration."""
    # Imported lazily so `python -m luim.config.loader` doesn't import itself twice.
    from luim.config.loader import get_config

    return Settings.from_config(get_config())
