"""Validated configuration for the Refund Resolution Reference Agent (M8).

Security guarantee: NO provider SDK keys (OPENAI_API_KEY / GEMINI_API_KEY) are accepted
or used here. All LLM traffic flows strictly through Tomato AI Gateway.
"""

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

    service_name: str = "tomato-refund-agent"
    service_version: str = "0.1.0"
    environment: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://tomato:tomato_dev_password@localhost:5432/tomato_ai"

    # Gateway-only integration (dedicated team API key — NEVER a provider key)
    gateway_url: str = "http://gateway:8000"
    refund_agent_api_key: str | None = None
    refund_agent_model: str = "auto"
    refund_agent_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    refund_agent_max_tool_rounds: int = Field(default=5, ge=1, le=10)

    # M6 Prompt Registry integration
    refund_agent_prompt_name: str = "refund-resolution-agent"
    refund_agent_prompt_version: int | None = None
    refund_agent_use_prompt_registry: bool = True

    # Configurable deterministic refund policy
    refund_window_days: int = Field(default=30, ge=1, le=365)
    allow_cancelled_paid_orders: bool = True
    allow_pending_orders: bool = False
    allow_partial_refunds: bool = True
    block_duplicate_pending: bool = True

    # Optional service-level authentication token for Refund Agent APIs
    refund_agent_service_token: str | None = None
    refund_agent_seed_on_startup: bool = False

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @field_validator("refund_agent_api_key", "refund_agent_service_token", mode="before")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
