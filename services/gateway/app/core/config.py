"""Validated environment configuration for the Gateway service."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.accounting.pricing import DEFAULT_MODEL_PRICING_JSON


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    service_name: str = "tomato-gateway"
    service_version: str = "0.1.0"
    environment: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"
    tomato_eval_mode: bool = False

    secret_key: str = Field(default="dev-only-change-me", min_length=8)

    database_url: str = "postgresql+asyncpg://tomato:tomato_dev_password@localhost:5432/tomato_ai"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=100)

    redis_url: str = "redis://localhost:6379/0"
    redis_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    # OpenAI configuration (never hardcoded credentials)
    openai_api_key: str | None = None
    openai_model: str = "gpt-5.4-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_seconds: float = Field(default=60.0, gt=0, le=300)

    # Gemini OpenAI-compatible configuration (gemini-2.0-flash retired 2026-06-01)
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_timeout_seconds: float = Field(default=60.0, gt=0, le=300)

    default_provider: Literal["openai", "gemini"] = "openai"

    # M2 routing, retries, failover, and Redis-backed circuit breaker
    routing_fallback_enabled: bool = True
    routing_max_retries: int = Field(default=2, ge=0, le=5)
    routing_retry_base_delay_seconds: float = Field(default=0.2, ge=0.0, le=10.0)
    routing_retry_max_delay_seconds: float = Field(default=2.0, ge=0.0, le=30.0)
    circuit_breaker_enabled: bool = True
    circuit_breaker_failure_threshold: int = Field(default=3, ge=1, le=50)
    circuit_breaker_recovery_timeout_seconds: float = Field(default=30.0, ge=1.0, le=600.0)
    circuit_breaker_half_open_success_threshold: int = Field(default=1, ge=1, le=10)
    circuit_breaker_key_prefix: str = "tomato:cb"

    # Configurable quality scores for best_quality routing (comma-separated provider_or_model=score)
    routing_quality_scores: str = (
        "openai=92,gemini=88,gpt-5.4-mini=93,gpt-5-nano=82,"
        "gemini-3.5-flash-lite=89,gemini-2.5-flash-lite=85"
    )

    # Safe per-request chaos testing header (automatically disabled in production)
    chaos_hook_enabled: bool = True

    # M3 budgets, rate limiting, token accounting, and configurable INR pricing
    rate_limit_enabled: bool = True
    rate_limit_key_prefix: str = "tomato:rl"
    rate_limit_fail_mode: Literal["open", "closed"] = "open"
    budget_enforcement_enabled: bool = True
    budget_reservation_ttl_seconds: int = Field(default=120, ge=15, le=3600)
    default_completion_token_reserve: int = Field(default=512, ge=1, le=32768)
    # JSON mapping of "provider/model" -> {"input_per_1m_inr": "...", "output_per_1m_inr": "...", "source": "...", "verified": true}
    model_pricing_json: str = DEFAULT_MODEL_PRICING_JSON

    # M4 semantic caching (PostgreSQL + pgvector)
    semantic_cache_enabled: bool = True
    embedding_api_key: str | None = None
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=1, le=8192)
    embedding_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    cache_default_ttl_seconds: int = Field(default=3600, ge=1, le=604800)
    cache_default_similarity_threshold: float = Field(default=0.92, ge=0.5, le=1.0)
    cache_top_k: int = Field(default=3, ge=1, le=20)
    cache_max_temperature: float = Field(default=1.0, ge=0.0, le=2.0)

    # M7 asynchronous observability & Redis Streams tracing
    trace_enabled: bool = True
    trace_stream_key: str = "tomato:traces"
    trace_stream_maxlen: int = Field(default=50000, ge=100, le=500000)
    trace_dlq_key: str = "tomato:traces:dlq"
    trace_redis_mode: Literal["best_effort", "strict"] = "best_effort"
    trace_retention_days: int = Field(default=30, ge=1, le=365)

    # Explicit CORS origins (comma-separated in env)
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @field_validator("openai_api_key", "gemini_api_key", "embedding_api_key", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("secret_key")
    @classmethod
    def _validate_secret_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("SECRET_KEY must not be blank.")
        return stripped

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        return origins

    @property
    def quality_score_map(self) -> dict[str, float]:
        """Parse ROUTING_QUALITY_SCORES ('openai=92,gemini=88,...') into a float mapping."""
        scores: dict[str, float] = {}
        for item in self.routing_quality_scores.split(","):
            entry = item.strip()
            if not entry or "=" not in entry:
                continue
            key, raw_val = entry.split("=", 1)
            k = key.strip().lower()
            if not k:
                continue
            try:
                scores[k] = float(raw_val.strip())
            except ValueError:
                continue
        return scores

    @property
    def effective_chaos_enabled(self) -> bool:
        """Chaos hook is never active in production regardless of env flag."""
        return self.chaos_hook_enabled and self.environment != "production"

    @property
    def openai_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)

    def validate_production_safety(self) -> None:
        """Fail fast on unsafe defaults when running in production."""
        if self.environment == "production" and (
            self.secret_key.startswith("dev-only") or self.secret_key.startswith("change-me")
        ):
            raise ValueError("SECRET_KEY must be set to a strong unique value in production.")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_production_safety()
    return settings
