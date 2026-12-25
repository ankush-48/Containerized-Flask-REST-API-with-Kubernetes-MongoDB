"""Settings from the environment. The process refuses to start when one is missing or wrong."""

from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,38}$")]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    # The user and password are separate from the host, so only they need to be Kubernetes secrets.
    mongo_host: str = "localhost:27017"
    mongo_database: Name = "tasks"
    mongo_user: str | None = None
    mongo_password: SecretStr | None = None
    mongo_timeout_ms: int = Field(default=3000, ge=100, le=30_000)

    api_token: SecretStr = Field(min_length=24)
    rate_limit: str = "300 per minute"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    metrics_port: int = Field(default=9100, ge=0, le=65535)
