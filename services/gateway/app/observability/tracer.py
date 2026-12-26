"""Asynchronous Redis Streams trace producer (M7).

Privacy invariants:
- NEVER stores raw API keys, credentials, passwords, or secrets.
- NEVER stores raw user prompts, provider responses, prompt variables, or PII values.
- Only safe metadata, PII category names (e.g. ``["EMAIL"]``), and redacted short summaries.
- Gateway NEVER performs synchronous PostgreSQL trace writes.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.core.logging import redact_sensitive_text

logger = logging.getLogger(__name__)


class TraceEnqueueError(RuntimeError):
    """Raised only when TRACE_REDIS_MODE='strict' and Redis enqueue fails."""


@dataclass
class TraceEvent:
    request_id: str
    timestamp: str
    endpoint: str
    http_status: int
    status: str
    requested_model: str
    team_id: str | None = None
    api_key_id: str | None = None
    api_key_prefix: str | None = None
    error_code: str | None = None
    request_type: str = "chat_completion"
    is_streaming: bool = False
    stream_error_stage: str | None = None
    duration_ms: float = 0.0

    # Model & routing
    selected_provider: str | None = None
    selected_model: str | None = None
    routing_policy: str | None = None
    fallback_provider: str | None = None
    fallback_model: str | None = None
    fallback_used: bool = False
    retry_count: int = 0
    attempt_count: int = 0
    provider_failure_reason: str | None = None
    circuit_breaker_outcome: str | None = None

    # Tokens & cost (None when pricing is unconfigured — never fabricated 0)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    usage_source: str = "unavailable"
    cost_inr: str | None = None
    pricing_status: str = "unconfigured"

    # Cache
    cache_outcome: str = "bypass"
    cache_lookup_ms: float | None = None
    cache_similarity: float | None = None
    cache_savings_estimate_inr: str | None = None

    # Guardrails (categories & outcomes only)
    pii_detected: bool = False
    pii_categories: list[str] = field(default_factory=list)
    blocked_topic_outcome: str | None = None
    prompt_injection_outcome: str | None = None
    output_redaction_outcome: str | None = None
    json_schema_outcome: str | None = None
    repair_retry_outcome: str | None = None

    # Prompt & evaluation references (IDs/versions only)
    prompt_id: str | None = None
    prompt_version: int | None = None
    eval_run_id: str | None = None
    eval_combination_id: str | None = None

    # Performance breakdown
    gateway_overhead_ms: float | None = None
    provider_duration_ms: float | None = None
    queue_enqueue_ms: float | None = None

    def to_sanitized_dict(self) -> dict[str, Any]:
        """Serialize strictly sanitized metadata safe for Redis Stream transport."""
        data = asdict(self)
        if data["provider_failure_reason"]:
            data["provider_failure_reason"] = redact_sensitive_text(
                str(data["provider_failure_reason"])
            )[:240]
        if data["error_code"]:
            data["error_code"] = str(data["error_code"])[:64]
        # Ensure cost stays string or None (never float precision loss or fake 0).
        if isinstance(data["cost_inr"], Decimal):
            data["cost_inr"] = str(data["cost_inr"])
        if isinstance(data["cache_savings_estimate_inr"], Decimal):
            data["cache_savings_estimate_inr"] = str(data["cache_savings_estimate_inr"])
        # Only keep uppercase short category names, never raw matched values.
        data["pii_categories"] = sorted(
            {
                str(cat).upper()[:32]
                for cat in (data["pii_categories"] or [])
                if cat and str(cat).replace("_", "").isalnum()
            }
        )
        return data


@dataclass
class TraceProducerStats:
    enqueued_count: int = 0
    dropped_count: int = 0
    error_count: int = 0
    total_enqueue_ms: float = 0.0
    last_error: str | None = None

    def snapshot(self) -> dict[str, Any]:
        avg_ms = (
            round(self.total_enqueue_ms / self.enqueued_count, 3)
            if self.enqueued_count > 0
            else None
        )
        return {
            "enqueued_count": self.enqueued_count,
            "dropped_count": self.dropped_count,
            "error_count": self.error_count,
            "avg_enqueue_ms": avg_ms,
            "last_error": self.last_error,
        }


class TraceProducer:
    """Non-blocking Redis Streams producer for Gateway request traces."""

    def __init__(
        self,
        redis_client: Any | None,
        *,
        enabled: bool = True,
        stream_key: str = "tomato:traces",
        maxlen: int = 50000,
        redis_mode: str = "best_effort",  # "best_effort" | "strict"
    ) -> None:
        self._redis = redis_client
        self.enabled = enabled
        self.stream_key = stream_key
        self.maxlen = max(100, int(maxlen))
        self.redis_mode = redis_mode if redis_mode in ("best_effort", "strict") else "best_effort"
        self.stats = TraceProducerStats()

    def build_now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    async def enqueue(self, event: TraceEvent) -> float | None:
        """Enqueue a sanitized TraceEvent onto Redis Streams without DB writes.

        Returns enqueue duration in milliseconds when enqueued, or None when skipped/dropped.
        """
        if not self.enabled:
            return None

        if self._redis is None:
            self.stats.dropped_count += 1
            self.stats.last_error = "redis_client_unavailable"
            if self.redis_mode == "strict":
                raise TraceEnqueueError("Trace pipeline unavailable (Redis client missing).")
            return None

        started = time.perf_counter()
        try:
            payload = event.to_sanitized_dict()
            # Store enqueue duration as best-effort estimate prior to XADD; updated in stats.
            await self._redis.xadd(
                self.stream_key,
                {
                    "request_id": event.request_id,
                    "event": json.dumps(payload, separators=(",", ":")),
                    "enqueued_at": self.build_now_iso(),
                },
                maxlen=self.maxlen,
                approximate=True,
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
            self.stats.enqueued_count += 1
            self.stats.total_enqueue_ms += elapsed_ms
            return elapsed_ms
        except Exception as exc:
            err_name = type(exc).__name__
            self.stats.error_count += 1
            self.stats.dropped_count += 1
            self.stats.last_error = err_name
            logger.warning("Trace enqueue failed request_id=%s err=%s", event.request_id, err_name)
            if self.redis_mode == "strict":
                raise TraceEnqueueError(f"Trace pipeline unavailable ({err_name}).") from exc
            return None

    async def queue_length(self) -> int | None:
        if self._redis is None:
            return None
        try:
            return int(await self._redis.xlen(self.stream_key))
        except Exception:
            return None
