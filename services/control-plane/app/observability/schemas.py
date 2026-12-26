"""Pydantic v2 schemas for M7 Observability, Traces & Analytics."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ObservabilitySummary(BaseModel):
    team_id: uuid.UUID
    range_start: datetime
    range_end: datetime
    total_requests: int
    successful_requests: int
    failed_requests: int
    http_4xx_count: int
    http_5xx_count: int
    success_rate_percent: float | None
    error_rate_percent: float | None
    requests_per_minute: float
    avg_latency_ms: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    p99_latency_ms: float | None
    avg_provider_latency_ms: float | None
    avg_gateway_overhead_ms: float | None
    total_input_tokens: int
    total_output_tokens: int
    total_tokens: int
    provider_usage_requests: int
    estimated_usage_requests: int
    unavailable_usage_requests: int
    total_spend_inr: Decimal | None
    unconfigured_pricing_requests: int
    cache_hits: int
    cache_misses: int
    cache_bypasses: int
    cache_hit_rate_percent: float | None
    cache_savings_estimate_inr: Decimal
    fallback_count: int
    retry_count: int
    guardrail_blocked_count: int
    pii_redacted_count: int
    prompt_injection_count: int
    json_schema_repair_count: int


class TimeBucketPoint(BaseModel):
    bucket: str
    total_requests: int
    successful_requests: int
    failed_requests: int
    error_rate_percent: float | None
    avg_latency_ms: float | None
    p95_latency_ms: float | None
    spend_inr: Decimal | None
    cache_hits: int
    cache_misses: int


class ProviderAnalyticsItem(BaseModel):
    provider: str
    model: str
    total_requests: int
    successful_requests: int
    failed_requests: int
    failure_rate_percent: float | None
    avg_latency_ms: float | None
    fallback_count: int
    retry_count: int
    total_tokens: int
    spend_inr: Decimal | None
    unconfigured_pricing_requests: int


class TraceListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request_id: str
    team_id: uuid.UUID | None
    api_key_prefix: str | None
    timestamp: datetime
    request_type: str
    is_streaming: bool
    http_status: int
    status: str
    requested_model: str
    selected_provider: str | None
    selected_model: str | None
    routing_policy: str | None
    fallback_used: bool
    retry_count: int
    duration_ms: float
    total_tokens: int
    usage_source: str
    cost_inr: Decimal | None
    pricing_status: str
    cache_outcome: str
    pii_detected: bool
    prompt_version: int | None
    eval_run_id: uuid.UUID | None


class TraceDetail(TraceListItem):
    api_key_id: uuid.UUID | None
    endpoint: str
    error_code: str | None
    stream_error_stage: str | None
    fallback_provider: str | None
    fallback_model: str | None
    attempt_count: int
    provider_failure_reason: str | None
    circuit_breaker_outcome: str | None
    input_tokens: int
    output_tokens: int
    cache_lookup_ms: float | None
    cache_similarity: float | None
    cache_savings_estimate_inr: Decimal | None
    pii_categories: list[str]
    blocked_topic_outcome: str | None
    prompt_injection_outcome: str | None
    output_redaction_outcome: str | None
    json_schema_outcome: str | None
    repair_retry_outcome: str | None
    prompt_id: uuid.UUID | None
    eval_combination_id: uuid.UUID | None
    gateway_overhead_ms: float | None
    provider_duration_ms: float | None
    queue_enqueue_ms: float | None
    worker_processing_ms: float | None


class TraceListResponse(BaseModel):
    items: list[TraceListItem]
    total: int
    limit: int
    offset: int


class QueueHealthResponse(BaseModel):
    stream_key: str
    dlq_key: str
    consumer_group: str
    stream_length: int | None
    dlq_length: int | None
    pending_count: int | None
    redis_available: bool
    worker_stats: dict[str, Any] = Field(default_factory=dict)


class RetentionCleanupResponse(BaseModel):
    retention_days: int
    deleted_count: int
    cutoff: datetime
