"""Application configuration.

All settings come from environment variables (or a `.env` file in the project
root). Nothing secret is hard-coded: API keys and passwords default to empty and
features that need them stay disabled until they are provided.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
BACKEND_DIR: Path = PROJECT_ROOT / "backend"
RULES_DIR: Path = BACKEND_DIR / "rules"
DATA_DIR: Path = PROJECT_ROOT / "data"

LLMProviderName = Literal["mock", "gemini", "openai", "anthropic", "ollama"]


class Settings(BaseSettings):
    """Typed settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = "AIOps Sentinel"
    log_level: str = "INFO"
    log_json: bool = False
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    # --- Security ---
    secret_key: SecretStr = SecretStr("change-me")
    access_token_expire_minutes: int = 480
    jwt_algorithm: str = "HS256"
    seed_admin_password: SecretStr = SecretStr("")
    seed_approver_password: SecretStr = SecretStr("")
    seed_operator_password: SecretStr = SecretStr("")
    seed_viewer_password: SecretStr = SecretStr("")

    # --- PostgreSQL ---
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "aiops"
    postgres_password: SecretStr = SecretStr("aiops_dev_password")
    postgres_db: str = "aiops"
    postgres_test_db: str = "aiops_test"
    db_pool_size: int = 10
    db_max_overflow: int = 5

    # --- ChromaDB ---
    chroma_host: str = "localhost"
    chroma_port: int = 8001
    embedding_provider: Literal["onnx", "hash", "openai", "gemini"] = "onnx"
    rag_min_similarity: float = Field(default=0.35, ge=0.0, le=1.0)

    # --- Monitoring ---
    prometheus_url: str = "http://localhost:9090"
    grafana_url: str = "http://localhost:3000"

    # --- LLM ---
    llm_provider: LLMProviderName = "mock"
    llm_model: str = ""
    llm_temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    llm_timeout_seconds: int = 60
    google_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    ollama_base_url: str = "http://localhost:11434"

    # --- Live monitoring (ShopStack) ---
    shopstack_log_dir: str = str(PROJECT_ROOT / "data" / "shopstack-logs")
    scheduler_enabled: bool = True
    monitor_interval_seconds: int = Field(default=15, ge=5, le=300)
    metric_history_interval_seconds: int = Field(default=60, ge=15, le=3600)
    predictive_interval_seconds: int = Field(default=300, ge=60, le=86400)

    # --- Simulation / remediation ---
    simulation_mode: Literal["auto", "live", "synthetic"] = "auto"
    auto_remediate_low_risk: bool = False

    # --- Notifications ---
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""
    notify_email_to: str = ""
    slack_webhook_url: SecretStr = SecretStr("")

    # --- Uploads ---
    max_upload_mb: int = Field(default=10, ge=1, le=100)

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        return value.upper()

    # ------------------------------------------------------------------ helpers
    def database_url(self, *, test: bool = False, driver: str = "asyncpg") -> str:
        """SQLAlchemy URL. `driver` is `asyncpg` for the app, `psycopg` for LangGraph."""
        db = self.postgres_test_db if test else self.postgres_db
        password = self.postgres_password.get_secret_value()
        return (
            f"postgresql+{driver}://{self.postgres_user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{db}"
        )

    def psycopg_conninfo(self, *, test: bool = False) -> str:
        """Plain libpq connection string for the LangGraph checkpointer."""
        db = self.postgres_test_db if test else self.postgres_db
        password = self.postgres_password.get_secret_value()
        return (
            f"postgresql://{self.postgres_user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{db}"
        )

    @property
    def is_test(self) -> bool:
        return self.app_env == "test"

    @property
    def secret_key_is_default(self) -> bool:
        return self.secret_key.get_secret_value() in {"", "change-me"}

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings instance (call `get_settings.cache_clear()` in tests to reload)."""
    return Settings()
