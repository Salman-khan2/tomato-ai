"""Validated environment configuration for the Control Plane service."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    service_name: str = "tomato-control-plane"
    service_version: str = "0.1.0"
    environment: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    secret_key: str = Field(default="dev-only-change-me", min_length=8)

    database_url: str = "postgresql+asyncpg://tomato:tomato_dev_password@localhost:5432/tomato_ai"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=100)

    redis_url: str = "redis://localhost:6379/0"
    redis_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    default_provider: Literal["openai", "gemini"] = "openai"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Safe provider status flags (never exposed as keys to frontend).
    openai_api_key: str | None = None
    openai_model: str = "gpt-5.4-mini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"

    # M6 Evaluation runner -> Gateway configuration (never hardcode API keys)
    gateway_url: str = "http://gateway:8000"
    eval_request_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    eval_gateway_api_key: str | None = None

    # M7 Observability queue & retention configuration
    trace_stream_key: str = "tomato:traces"
    trace_dlq_key: str = "tomato:traces:dlq"
    trace_consumer_group: str = "tomato-trace-workers"
    trace_retention_days: int = Field(default=30, ge=1, le=365)

    @field_validator("openai_api_key", "gemini_api_key", "eval_gateway_api_key", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def openai_configured(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
