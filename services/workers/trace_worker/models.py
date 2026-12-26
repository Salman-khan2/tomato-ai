"""Standalone SQLAlchemy model matching migration 0006_m7_observability."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class RequestTrace(Base):
    __tablename__ = "request_traces"
    __table_args__ = (
        Index("ix_request_traces_team_timestamp", "team_id", "timestamp"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    team_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), index=True, nullable=True)
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    api_key_prefix: Mapped[str | None] = mapped_column(String(20), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    endpoint: Mapped[str] = mapped_column(String(120), nullable=False, default="/v1/chat/completions")
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_type: Mapped[str] = mapped_column(String(30), nullable=False, default="chat_completion")
    is_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stream_error_stage: Mapped[str | None] = mapped_column(String(30), nullable=True)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    requested_model: Mapped[str] = mapped_column(String(120), nullable=False)
    selected_provider: Mapped[str | None] = mapped_column(String(30), index=True, nullable=True)
    selected_model: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    routing_policy: Mapped[str | None] = mapped_column(String(50), nullable=True)
    fallback_provider: Mapped[str | None] = mapped_column(String(30), nullable=True)
    fallback_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    provider_failure_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    circuit_breaker_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)

    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage_source: Mapped[str] = mapped_column(String(20), nullable=False, default="unavailable")
    cost_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)
    pricing_status: Mapped[str] = mapped_column(String(30), nullable=False, default="unconfigured")

    cache_outcome: Mapped[str] = mapped_column(String(20), nullable=False, default="bypass")
    cache_lookup_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    cache_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    cache_savings_estimate_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)

    pii_detected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pii_categories: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False, default=list)
    blocked_topic_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    prompt_injection_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    output_redaction_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    json_schema_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    repair_retry_outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)

    prompt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eval_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), index=True, nullable=True)
    eval_combination_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)

    gateway_overhead_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    provider_duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    queue_enqueue_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    worker_processing_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
