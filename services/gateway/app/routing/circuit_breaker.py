"""Redis-backed distributed circuit breaker and latency tracker for LLM providers.

Redis key layout (per provider, configurable prefix for test isolation):
- ``{prefix}:{provider}:state``               -> "closed" | "open" | "half_open"
- ``{prefix}:{provider}:failures``            -> integer consecutive failure counter
- ``{prefix}:{provider}:opened_at``           -> unix timestamp (float) when circuit opened
- ``{prefix}:{provider}:half_open_successes`` -> integer consecutive successes in half-open
- ``{prefix}:{provider}:half_open_probe``     -> lease key (SET NX EX) limiting concurrent probes
- ``{prefix}:{provider}:latency_ema_ms``      -> float exponential moving average latency in ms

Fail-open guarantee:
If Redis is temporarily unreachable, breaker calls log a warning and allow traffic
rather than taking down the entire gateway.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.providers.base import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class CircuitSnapshot:
    """Point-in-time read-only view of a provider's circuit breaker."""

    provider: str
    state: CircuitState
    failure_count: int
    retry_after_seconds: int
    latency_ema_ms: float | None = None
    redis_available: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "state": self.state.value,
            "failure_count": self.failure_count,
            "retry_after_seconds": self.retry_after_seconds,
            "latency_ema_ms": round(self.latency_ema_ms, 2) if self.latency_ema_ms is not None else None,
            "redis_available": self.redis_available,
        }


def is_circuit_tripping_error(exc: Exception) -> bool:
    """Return True only for upstream outage/throttling errors, never user 400 errors."""
    if isinstance(exc, ProviderNotConfiguredError):
        return False
    if isinstance(
        exc,
        (ProviderTimeoutError, ProviderRateLimitError, ProviderAuthenticationError),
    ):
        return True
    if isinstance(exc, ProviderError):
        return exc.status_code == 429 or exc.status_code >= 500
    return True


class RedisCircuitBreaker:
    """Async Redis-backed circuit breaker safe across multiple gateway replicas."""

    def __init__(
        self,
        redis_client: Any | None,
        *,
        enabled: bool = True,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        half_open_success_threshold: int = 1,
        probe_lease_seconds: int = 15,
        key_prefix: str = "tomato:cb",
        latency_ema_alpha: float = 0.3,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._redis = redis_client
        self.enabled = enabled
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout_seconds = max(1.0, recovery_timeout_seconds)
        self.half_open_success_threshold = max(1, half_open_success_threshold)
        self.probe_lease_seconds = max(5, probe_lease_seconds)
        self._prefix = key_prefix.rstrip(":")
        self._alpha = latency_ema_alpha
        self._clock = clock or time.time

        # TTL keeps stale counters from accumulating forever in Redis.
        self._state_ttl_seconds = max(300, int(self.recovery_timeout_seconds * 10))

    def _key(self, provider: str, field: str) -> str:
        return f"{self._prefix}:{provider.strip().lower()}:{field}"

    @staticmethod
    def _decode(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, bytes):
            return value.decode("utf-8")
        return str(value)

    async def get_snapshot(self, provider: str) -> CircuitSnapshot:
        """Read current circuit state, transitioning OPEN -> HALF_OPEN after cooldown."""
        if not self.enabled or self._redis is None:
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                redis_available=self._redis is not None,
            )

        try:
            raw_state = self._decode(await self._redis.get(self._key(provider, "state")))
            raw_failures = self._decode(await self._redis.get(self._key(provider, "failures")))
            raw_opened_at = self._decode(await self._redis.get(self._key(provider, "opened_at")))
            raw_latency = self._decode(await self._redis.get(self._key(provider, "latency_ema_ms")))

            failure_count = int(raw_failures) if raw_failures is not None else 0
            latency_ms = float(raw_latency) if raw_latency is not None else None
            state = CircuitState(raw_state) if raw_state in {s.value for s in CircuitState} else CircuitState.CLOSED

            if state == CircuitState.OPEN:
                now = self._clock()
                opened_at = float(raw_opened_at) if raw_opened_at is not None else now
                elapsed = now - opened_at
                if elapsed >= self.recovery_timeout_seconds:
                    await self._redis.set(
                        self._key(provider, "state"),
                        CircuitState.HALF_OPEN.value,
                        ex=self._state_ttl_seconds,
                    )
                    return CircuitSnapshot(
                        provider=provider,
                        state=CircuitState.HALF_OPEN,
                        failure_count=failure_count,
                        retry_after_seconds=0,
                        latency_ema_ms=latency_ms,
                    )
                remaining = max(1, int(self.recovery_timeout_seconds - elapsed + 0.999))
                return CircuitSnapshot(
                    provider=provider,
                    state=CircuitState.OPEN,
                    failure_count=failure_count,
                    retry_after_seconds=remaining,
                    latency_ema_ms=latency_ms,
                )

            return CircuitSnapshot(
                provider=provider,
                state=state,
                failure_count=failure_count,
                retry_after_seconds=0,
                latency_ema_ms=latency_ms,
            )
        except Exception as exc:
            logger.warning(
                "Circuit breaker Redis read failed provider=%s error=%s (failing open).",
                provider,
                type(exc).__name__,
            )
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                redis_available=False,
            )

    async def allow_request(self, provider: str) -> tuple[bool, CircuitSnapshot]:
        """Return whether a request may be attempted against ``provider``."""
        snapshot = await self.get_snapshot(provider)
        if not self.enabled or self._redis is None or not snapshot.redis_available:
            return True, snapshot

        if snapshot.state == CircuitState.CLOSED:
            return True, snapshot

        if snapshot.state == CircuitState.OPEN:
            return False, snapshot

        # HALF_OPEN: allow a single probe request using atomic SET NX EX lease.
        try:
            acquired = await self._redis.set(
                self._key(provider, "half_open_probe"),
                "1",
                nx=True,
                ex=self.probe_lease_seconds,
            )
            return bool(acquired), snapshot
        except Exception as exc:
            logger.warning(
                "Circuit breaker probe lock failed provider=%s error=%s (failing open).",
                provider,
                type(exc).__name__,
            )
            return True, snapshot

    async def record_success(self, provider: str, *, latency_ms: float | None = None) -> CircuitSnapshot:
        """Record a successful upstream response and update EMA latency."""
        if not self.enabled or self._redis is None:
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                latency_ema_ms=latency_ms,
                redis_available=self._redis is not None,
            )

        try:
            if latency_ms is not None and latency_ms >= 0:
                await self._update_latency_ema(provider, latency_ms)

            raw_state = self._decode(await self._redis.get(self._key(provider, "state")))
            state = CircuitState(raw_state) if raw_state in {s.value for s in CircuitState} else CircuitState.CLOSED

            if state == CircuitState.HALF_OPEN:
                successes = int(await self._redis.incr(self._key(provider, "half_open_successes")))
                await self._redis.expire(self._key(provider, "half_open_successes"), self._state_ttl_seconds)
                await self._redis.delete(self._key(provider, "half_open_probe"))
                if successes >= self.half_open_success_threshold:
                    await self._reset_keys(provider)
                    return await self.get_snapshot(provider)
                return await self.get_snapshot(provider)

            # Reset failure counter on normal closed-state success.
            await self._redis.delete(self._key(provider, "failures"))
            return await self.get_snapshot(provider)
        except Exception as exc:
            logger.warning(
                "Circuit breaker Redis success write failed provider=%s error=%s.",
                provider,
                type(exc).__name__,
            )
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                redis_available=False,
            )

    async def record_failure(self, provider: str, exc: Exception) -> CircuitSnapshot:
        """Record an upstream error; non-tripping client errors are ignored."""
        if not is_circuit_tripping_error(exc):
            # If a HALF_OPEN probe fails with a client 400 error, release the lease immediately
            # so another healthy request can probe without waiting for lease expiry.
            if self.enabled and self._redis is not None:
                try:
                    raw_state = self._decode(await self._redis.get(self._key(provider, "state")))
                    if raw_state == CircuitState.HALF_OPEN.value:
                        await self._redis.delete(self._key(provider, "half_open_probe"))
                except Exception:
                    pass
            return await self.get_snapshot(provider)

        if not self.enabled or self._redis is None:
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                redis_available=self._redis is not None,
            )

        try:
            raw_state = self._decode(await self._redis.get(self._key(provider, "state")))
            state = CircuitState(raw_state) if raw_state in {s.value for s in CircuitState} else CircuitState.CLOSED

            # Any failure in HALF_OPEN immediately re-opens the circuit.
            if state == CircuitState.HALF_OPEN:
                await self._open_circuit(provider, failure_count=self.failure_threshold)
                await self._redis.delete(self._key(provider, "half_open_probe"))
                await self._redis.delete(self._key(provider, "half_open_successes"))
                return await self.get_snapshot(provider)

            failures = int(await self._redis.incr(self._key(provider, "failures")))
            await self._redis.expire(self._key(provider, "failures"), self._state_ttl_seconds)

            if failures >= self.failure_threshold:
                await self._open_circuit(provider, failure_count=failures)
            return await self.get_snapshot(provider)
        except Exception as redis_exc:
            logger.warning(
                "Circuit breaker Redis failure write failed provider=%s error=%s.",
                provider,
                type(redis_exc).__name__,
            )
            return CircuitSnapshot(
                provider=provider,
                state=CircuitState.CLOSED,
                failure_count=0,
                retry_after_seconds=0,
                redis_available=False,
            )

    async def get_latency_ema(self, provider: str) -> float | None:
        if self._redis is None:
            return None
        try:
            raw = self._decode(await self._redis.get(self._key(provider, "latency_ema_ms")))
            return float(raw) if raw is not None else None
        except Exception:
            return None

    async def reset(self, provider: str) -> None:
        """Manually reset a provider circuit to CLOSED (useful in tests/ops)."""
        if self._redis is None:
            return
        await self._reset_keys(provider)

    async def _open_circuit(self, provider: str, *, failure_count: int) -> None:
        now = self._clock()
        await self._redis.set(
            self._key(provider, "state"),
            CircuitState.OPEN.value,
            ex=self._state_ttl_seconds,
        )
        await self._redis.set(
            self._key(provider, "opened_at"),
            str(now),
            ex=self._state_ttl_seconds,
        )
        await self._redis.set(
            self._key(provider, "failures"),
            str(failure_count),
            ex=self._state_ttl_seconds,
        )
        # Clear half-open counters on every open transition (prevents multi-replica races).
        await self._redis.delete(
            self._key(provider, "half_open_successes"),
            self._key(provider, "half_open_probe"),
        )
        logger.warning(
            "Circuit breaker OPENED provider=%s failures=%d recovery_seconds=%s",
            provider,
            failure_count,
            self.recovery_timeout_seconds,
        )

    async def _reset_keys(self, provider: str) -> None:
        await self._redis.delete(
            self._key(provider, "state"),
            self._key(provider, "failures"),
            self._key(provider, "opened_at"),
            self._key(provider, "half_open_successes"),
            self._key(provider, "half_open_probe"),
        )
        logger.info("Circuit breaker CLOSED provider=%s", provider)

    async def _update_latency_ema(self, provider: str, latency_ms: float) -> None:
        key = self._key(provider, "latency_ema_ms")
        raw = self._decode(await self._redis.get(key))
        if raw is None:
            ema = latency_ms
        else:
            prev = float(raw)
            ema = self._alpha * latency_ms + (1.0 - self._alpha) * prev
        await self._redis.set(key, f"{ema:.3f}", ex=self._state_ttl_seconds)
