from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    database_url: str
    redis_url: str
    qdrant_url: str = "http://localhost:6333"
    cors_origins: list[str] = ["http://localhost:3000"]
    llm_model: str | None = None
    llm_fallback_model: str | None = None  # used when the main model is unavailable
    llm_api_key: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
