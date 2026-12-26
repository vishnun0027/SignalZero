"""Bootstrap configuration read from the environment.

Only values needed before the database can be read, or values that protect the
database contents, live here. Everything else is a runtime setting stored in the
database (see signalzero.settings).
"""

import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def env_file() -> str:
    """Path of the optional .env file; SIGNALZERO_ENV_FILE overrides it (tests use this)."""
    return os.environ.get("SIGNALZERO_ENV_FILE", ".env")


class Bootstrap(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    database_url: str = Field("", alias="DATABASE_URL")
    # Encrypts secrets saved in the UI and signs sessions.
    secret_key: str = Field("", alias="SECRET_KEY")
    admin_password: str = Field("", alias="ADMIN_PASSWORD")
    # Bearer token for scripts. SIGNALZERO_API_KEY is the 1.x name (sent as X-API-Key) and still works.
    api_token: str = Field("", alias="API_TOKEN")
    legacy_api_key: str = Field("", alias="SIGNALZERO_API_KEY")
    # 1.x data sources, read once by `signalzero import-legacy`.
    legacy_database_url: str = Field("", alias="LEGACY_DATABASE_URL")
    neo4j_uri: str = Field("", alias="NEO4J_URI")
    neo4j_username: str = Field("neo4j", alias="NEO4J_USERNAME")
    neo4j_password: str = Field("", alias="NEO4J_PASSWORD")
    redis_url: str = Field("", alias="REDIS_URL")
    log_level: str = Field("INFO", alias="LOG_LEVEL")
    log_format: str = Field("text", alias="LOG_FORMAT")
    debug: bool = Field(False, alias="DEBUG")
    db_pool_size: int = Field(8, alias="DB_POOL_SIZE")
    worker_heartbeat_file: str = Field("/tmp/signalzero-worker.heartbeat", alias="WORKER_HEARTBEAT_FILE")

    @property
    def effective_api_token(self) -> str:
        return self.api_token or self.legacy_api_key


@lru_cache(maxsize=1)
def get_bootstrap() -> Bootstrap:
    return Bootstrap(_env_file=env_file())


def reset_bootstrap_cache() -> None:
    """Re-read the environment. Used by tests."""
    get_bootstrap.cache_clear()
