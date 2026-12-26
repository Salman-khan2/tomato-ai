"""Resilient execution engine: retries with exponential backoff, jitter, circuit breaker, and failover."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from app.providers.base import (
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUpstreamError,
)
from app.routing.circuit_breaker import CircuitSnapshot, RedisCircuitBreaker
from app.routing.policies import RoutingPolicy, allows_fallback
from app.routing.selector import SelectionResult

logger = logging.getLogger(__name__)


class AllProvidersUnavailableError(ProviderError):
    """Raised when every candidate provider is open, unconfigured, or exhausted."""

    def __init__(self, message: str, *, retry_after_seconds: int = 0) -> None:
        super().__init__(
            message,
            provider="gateway",
            status_code=503,
            error_type="service_unavailable",
            code="all_providers_unavailable",
        )
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class ExecutionResult:
    """Result metadata returned alongside a non-streaming completion payload."""

    response: dict[str, Any]
    provider_name: str
    resolved_model: str
    routing_policy: str
    selection_reason: str
    attempts: int
    fallback_used: bool
    latency_ms: float


@dataclass(frozen=True)
class StreamExecution:
    """Handle for an SSE stream whose first chunk (or failover) has been resolved."""

    provider_name: str
    resolved_model: str
    routing_policy: str
    selection_reason: str
    attempts: int
    fallback_used: bool
    chunks: AsyncIterator[dict[str, Any]]


def is_retryable_error(exc: Exception) -> bool:
    """Return True for transient upstream errors safe to retry."""
    if isinstance(exc, ProviderNotConfiguredError):
        return False
    if isinstance(exc, (ProviderTimeoutError, ProviderRateLimitError)):
        return True
    if isinstance(exc, ProviderError):
        return exc.status_code in (429, 500, 502, 503, 504)
    return False


def is_non_retryable_client_error(exc: Exception) -> bool:
    """Return True for upstream 4xx errors that should not retry or fail over.

    Upstream auth failures (401/403) are excluded so a single provider's bad/expired
    credential can still fail over to a healthy secondary provider.
    """
    if isinstance(exc, ProviderError):
        return 400 <= exc.status_code < 500 and exc.status_code not in (401, 403, 408, 429)
    return False


def parse_chaos_fail_provider(header_value: str | None) -> str | None:
    """Parse ``X-Tomato-Chaos: fail-provider=<name>`` header strictly."""
    if not header_value:
        return None
    for part in header_value.split(","):
        token = part.strip()
        if token.lower().startswith("fail-provider="):
            name = token.split("=", 1)[1].strip().lower()
            return name or None
    return None


class ResilientExecutor:
    """Executes LLM requests across candidate chains with retries, backoff, and failover."""

    def __init__(
        self,
        circuit_breaker: RedisCircuitBreaker,
        *,
        max_retries: int = 2,
        base_delay_seconds: float = 0.2,
        max_delay_seconds: float = 2.0,
        fallback_enabled: bool = True,
        sleep_fn: Callable[[float], Any] | None = None,
        rng_fn: Callable[[], float] | None = None,
    ) -> None:
        self._breaker = circuit_breaker
        self.max_retries = max(0, max_retries)
        self.base_delay_seconds = max(0.0, base_delay_seconds)
        self.max_delay_seconds = max(self.base_delay_seconds, max_delay_seconds)
        self.fallback_enabled = fallback_enabled
        self._sleep = sleep_fn or asyncio.sleep
        self._rng = rng_fn or random.random

    def _compute_backoff(self, retry_index: int, *, retry_after_seconds: float | None = None) -> float:
        """Exponential backoff with jitter, honoring upstream Retry-After (capped)."""
        raw = min(self.max_delay_seconds, self.base_delay_seconds * (2**retry_index))
        delay = raw * (0.5 + 0.5 * self._rng())
        if retry_after_seconds is not None and retry_after_seconds >= 0:
            return min(self.max_delay_seconds, max(delay, retry_after_seconds))
        return delay

    async def execute_chat_completion(
        self,
        candidates: list[SelectionResult],
        payload: dict[str, Any],
        *,
        policy: RoutingPolicy,
        chaos_fail_provider: str | None = None,
    ) -> ExecutionResult:
        """Run a non-streaming completion with retries and cross-provider failover."""
        if not candidates:
            raise AllProvidersUnavailableError("No providers are available for this routing policy.")

        can_failover = allows_fallback(policy, global_fallback_enabled=self.fallback_enabled)
        chain = candidates if can_failover else candidates[:1]

        total_attempts = 0
        last_error: ProviderError | None = None
        skipped_open_retry_after: list[int] = []
        configured_candidates_seen = 0
        primary_failed_or_blocked = False
        chaos_target = chaos_fail_provider.strip().lower() if chaos_fail_provider else None

        for idx, candidate in enumerate(chain):
            provider = candidate.provider
            if not provider.is_configured:
                logger.info("Skipping unconfigured provider=%s", provider.name)
                continue
            configured_candidates_seen += 1

            # Per-request chaos hook: simulates a 503 WITHOUT altering circuit breaker state.
            if chaos_target and provider.name.lower() == chaos_target:
                total_attempts += 1
                primary_failed_or_blocked = True
                last_error = ProviderUpstreamError(
                    provider.name,
                    message=f"Simulated chaos failure for provider '{provider.name}'.",
                    status_code=503,
                )
                logger.warning("Chaos hook simulated failure provider=%s (breaker unchanged).", provider.name)
                continue

            allowed, snapshot = await self._breaker.allow_request(provider.name)
            if not allowed:
                logger.warning(
                    "Circuit breaker blocked provider=%s state=%s retry_after=%ss",
                    provider.name,
                    snapshot.state.value,
                    snapshot.retry_after_seconds,
                )
                skipped_open_retry_after.append(snapshot.retry_after_seconds)
                primary_failed_or_blocked = True
                continue

            req_payload = dict(payload)
            req_payload["model"] = candidate.resolved_model
            fallback_used = primary_failed_or_blocked

            for attempt in range(self.max_retries + 1):
                total_attempts += 1
                started = time.perf_counter()
                try:
                    response = await provider.chat_completion(req_payload)
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    await self._breaker.record_success(provider.name, latency_ms=latency_ms)
                    return ExecutionResult(
                        response=response,
                        provider_name=provider.name,
                        resolved_model=candidate.resolved_model,
                        routing_policy=policy.value,
                        selection_reason=candidate.selection_reason,
                        attempts=total_attempts,
                        fallback_used=fallback_used,
                        latency_ms=latency_ms,
                    )
                except ProviderError as exc:
                    last_error = exc
                    await self._breaker.record_failure(provider.name, exc)

                    # Do not retry or fail over non-retryable 4xx client errors (400, 404, 422, etc.).
                    if is_non_retryable_client_error(exc):
                        raise

                    if not is_retryable_error(exc):
                        primary_failed_or_blocked = True
                        break

                    if attempt < self.max_retries:
                        delay = self._compute_backoff(attempt, retry_after_seconds=exc.retry_after_seconds)
                        logger.warning(
                            "Retrying provider=%s attempt=%d/%d status=%s backoff=%.2fs",
                            provider.name,
                            attempt + 1,
                            self.max_retries + 1,
                            exc.status_code,
                            delay,
                        )
                        if delay > 0:
                            await self._sleep(delay)
                    else:
                        primary_failed_or_blocked = True
                        logger.warning(
                            "Exhausted retries for provider=%s status=%s; failing over if available.",
                            provider.name,
                            exc.status_code,
                        )

        if configured_candidates_seen == 0:
            primary_name = chain[0].provider.name
            raise ProviderNotConfiguredError(primary_name)

        if last_error is not None:
            raise last_error

        retry_after = min(skipped_open_retry_after) if skipped_open_retry_after else 0
        raise AllProvidersUnavailableError(
            "All candidate LLM providers are currently unavailable (circuit breakers open).",
            retry_after_seconds=retry_after,
        )

    async def open_stream(
        self,
        candidates: list[SelectionResult],
        payload: dict[str, Any],
        *,
        policy: RoutingPolicy,
        chaos_fail_provider: str | None = None,
    ) -> StreamExecution:
        """Open an SSE stream, allowing retry/failover strictly BEFORE the first chunk.

        Once the first chunk is received from a provider, streaming commits to that
        provider so responses from two different models are never spliced mid-stream.
        """
        if not candidates:
            raise AllProvidersUnavailableError("No providers are available for this routing policy.")

        can_failover = allows_fallback(policy, global_fallback_enabled=self.fallback_enabled)
        chain = candidates if can_failover else candidates[:1]

        total_attempts = 0
        last_error: ProviderError | None = None
        skipped_open_retry_after: list[int] = []
        configured_candidates_seen = 0
        primary_failed_or_blocked = False
        chaos_target = chaos_fail_provider.strip().lower() if chaos_fail_provider else None

        for idx, candidate in enumerate(chain):
            provider = candidate.provider
            if not provider.is_configured:
                continue
            configured_candidates_seen += 1

            # Per-request chaos hook: simulates a 503 BEFORE stream open without tripping breaker.
            if chaos_target and provider.name.lower() == chaos_target:
                total_attempts += 1
                primary_failed_or_blocked = True
                last_error = ProviderUpstreamError(
                    provider.name,
                    message=f"Simulated chaos failure for provider '{provider.name}'.",
                    status_code=503,
                )
                logger.warning("Chaos hook simulated stream failure provider=%s (breaker unchanged).", provider.name)
                continue

            allowed, snapshot = await self._breaker.allow_request(provider.name)
            if not allowed:
                skipped_open_retry_after.append(snapshot.retry_after_seconds)
                primary_failed_or_blocked = True
                continue

            req_payload = dict(payload)
            req_payload["model"] = candidate.resolved_model
            fallback_used = primary_failed_or_blocked

            for attempt in range(self.max_retries + 1):
                total_attempts += 1
                started = time.perf_counter()
                iterator = provider.stream_chat_completion(req_payload)
                try:
                    # Pull the very first chunk to verify the upstream stream actually opens.
                    first_chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    await self._breaker.record_success(provider.name, latency_ms=latency_ms)

                    async def _empty() -> AsyncIterator[dict[str, Any]]:
                        if False:  # pragma: no cover
                            yield {}

                    return StreamExecution(
                        provider_name=provider.name,
                        resolved_model=candidate.resolved_model,
                        routing_policy=policy.value,
                        selection_reason=candidate.selection_reason,
                        attempts=total_attempts,
                        fallback_used=fallback_used,
                        chunks=_empty(),
                    )
                except ProviderError as exc:
                    last_error = exc
                    await self._breaker.record_failure(provider.name, exc)
                    if is_non_retryable_client_error(exc):
                        raise
                    if not is_retryable_error(exc):
                        primary_failed_or_blocked = True
                        break
                    if attempt < self.max_retries:
                        delay = self._compute_backoff(attempt, retry_after_seconds=exc.retry_after_seconds)
                        if delay > 0:
                            await self._sleep(delay)
                    else:
                        primary_failed_or_blocked = True
                    continue

                first_chunk_latency_ms = (time.perf_counter() - started) * 1000.0

                async def _committed_stream(
                    head: dict[str, Any] = first_chunk,
                    tail: AsyncIterator[dict[str, Any]] = iterator,
                    pname: str = provider.name,
                    first_ms: float = first_chunk_latency_ms,
                ) -> AsyncIterator[dict[str, Any]]:
                    yield head
                    try:
                        async for item in tail:
                            yield item
                        await self._breaker.record_success(pname, latency_ms=first_ms)
                    except ProviderError as mid_exc:
                        await self._breaker.record_failure(pname, mid_exc)
                        raise

                return StreamExecution(
                    provider_name=provider.name,
                    resolved_model=candidate.resolved_model,
                    routing_policy=policy.value,
                    selection_reason=candidate.selection_reason,
                    attempts=total_attempts,
                    fallback_used=fallback_used,
                    chunks=_committed_stream(),
                )

        if configured_candidates_seen == 0:
            raise ProviderNotConfiguredError(chain[0].provider.name)

        if last_error is not None:
            raise last_error

        retry_after = min(skipped_open_retry_after) if skipped_open_retry_after else 0
        raise AllProvidersUnavailableError(
            "All candidate LLM providers are currently unavailable (circuit breakers open).",
            retry_after_seconds=retry_after,
        )

    async def snapshots_for(self, provider_names: list[str]) -> dict[str, CircuitSnapshot]:
        """Collect current circuit breaker snapshots for all requested providers."""
        return {name: await self._breaker.get_snapshot(name) for name in provider_names}
