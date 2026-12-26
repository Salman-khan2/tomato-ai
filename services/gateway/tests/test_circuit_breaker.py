"""Unit and Redis integration tests for the Redis-backed circuit breaker (M2)."""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from app.providers.base import (
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUpstreamError,
)
from app.routing.circuit_breaker import CircuitState, RedisCircuitBreaker


class FakeAsyncRedis:
    """In-memory async Redis stub implementing the commands used by RedisCircuitBreaker."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self.fail_next = False

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise ConnectionError("Simulated Redis outage")

    async def get(self, key: str) -> str | None:
        self._maybe_fail()
        return self._store.get(key)

    async def set(self, key: str, value: Any, *, nx: bool = False, ex: int | None = None) -> bool:
        self._maybe_fail()
        if nx and key in self._store:
            return False
        self._store[key] = str(value)
        return True

    async def incr(self, key: str) -> int:
        self._maybe_fail()
        current = int(self._store.get(key, "0")) + 1
        self._store[key] = str(current)
        return current

    async def expire(self, key: str, _seconds: int) -> bool:
        self._maybe_fail()
        return key in self._store

    async def delete(self, *keys: str) -> int:
        self._maybe_fail()
        removed = 0
        for key in keys:
            if key in self._store:
                del self._store[key]
                removed += 1
        return removed


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_circuit_breaker_full_lifecycle():
    redis = FakeAsyncRedis()
    clock = _FakeClock()
    cb = RedisCircuitBreaker(
        redis,
        failure_threshold=3,
        recovery_timeout_seconds=30,
        half_open_success_threshold=1,
        clock=clock,
    )

    # Starts CLOSED.
    allowed, snap = await cb.allow_request("openai")
    assert allowed is True
    assert snap.state == CircuitState.CLOSED

    # 2 failures keep circuit CLOSED.
    await cb.record_failure("openai", ProviderTimeoutError("openai"))
    await cb.record_failure("openai", ProviderRateLimitError("openai"))
    allowed, snap = await cb.allow_request("openai")
    assert allowed is True
    assert snap.state == CircuitState.CLOSED
    assert snap.failure_count == 2

    # 3rd failure opens the circuit.
    snap = await cb.record_failure("openai", ProviderUpstreamError("openai", status_code=503))
    assert snap.state == CircuitState.OPEN
    allowed, snap = await cb.allow_request("openai")
    assert allowed is False
    assert snap.retry_after_seconds == 30

    # After cooldown expires, transitions to HALF_OPEN with single probe lease.
    clock.advance(31)
    first_probe, snap = await cb.allow_request("openai")
    second_probe, _ = await cb.allow_request("openai")
    assert first_probe is True
    assert second_probe is False
    assert snap.state == CircuitState.HALF_OPEN

    # Probe failure immediately re-opens circuit.
    snap = await cb.record_failure("openai", ProviderTimeoutError("openai"))
    assert snap.state == CircuitState.OPEN

    # Advance past cooldown again, probe succeeds -> CLOSED.
    clock.advance(31)
    allowed, _ = await cb.allow_request("openai")
    assert allowed is True
    snap = await cb.record_success("openai", latency_ms=120.0)
    assert snap.state == CircuitState.CLOSED
    assert snap.failure_count == 0
    assert snap.latency_ema_ms == 120.0


async def test_client_errors_and_unconfigured_do_not_trip_breaker():
    redis = FakeAsyncRedis()
    cb = RedisCircuitBreaker(redis, failure_threshold=1)

    await cb.record_failure("openai", ProviderUpstreamError("openai", status_code=400))
    await cb.record_failure("openai", ProviderNotConfiguredError("openai"))

    allowed, snap = await cb.allow_request("openai")
    assert allowed is True
    assert snap.state == CircuitState.CLOSED
    assert snap.failure_count == 0


async def test_redis_outage_fails_open():
    redis = FakeAsyncRedis()
    cb = RedisCircuitBreaker(redis, failure_threshold=1)
    redis.fail_next = True

    allowed, snap = await cb.allow_request("openai")
    assert allowed is True
    assert snap.state == CircuitState.CLOSED
    assert snap.redis_available is False


async def test_latency_ema_updates_smoothly():
    redis = FakeAsyncRedis()
    cb = RedisCircuitBreaker(redis, latency_ema_alpha=0.5)
    await cb.record_success("gemini", latency_ms=100.0)
    snap = await cb.record_success("gemini", latency_ms=200.0)
    assert snap.latency_ema_ms == pytest.approx(150.0, rel=1e-2)


async def test_half_open_probe_released_on_non_tripping_400():
    redis = FakeAsyncRedis()
    clock = _FakeClock()
    cb = RedisCircuitBreaker(redis, failure_threshold=1, recovery_timeout_seconds=10, clock=clock)

    await cb.record_failure("openai", ProviderTimeoutError("openai"))
    clock.advance(11)
    assert (await cb.allow_request("openai"))[0] is True
    # Concurrent probe blocked while lease held.
    assert (await cb.allow_request("openai"))[0] is False

    # Non-tripping 400 releases probe lease immediately without re-opening.
    snap = await cb.record_failure("openai", ProviderUpstreamError("openai", status_code=400))
    assert snap.state == CircuitState.HALF_OPEN
    assert (await cb.allow_request("openai"))[0] is True


async def test_real_redis_circuit_breaker_lifecycle():
    """Real Redis integration test (auto-skipped if Redis server is not reachable)."""
    import redis.asyncio as aioredis

    redis_url = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/0")
    client = aioredis.from_url(redis_url, socket_connect_timeout=1.0, socket_timeout=1.0)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Live Redis not reachable at {redis_url}: {type(exc).__name__}")

    prefix = f"tomato:test:cb:{uuid.uuid4().hex[:8]}"
    provider = "openai"
    cb = RedisCircuitBreaker(
        client,
        failure_threshold=2,
        recovery_timeout_seconds=1.0,
        half_open_success_threshold=1,
        key_prefix=prefix,
    )
    try:
        assert (await cb.allow_request(provider))[0] is True
        await cb.record_failure(provider, ProviderTimeoutError(provider))
        assert (await cb.get_snapshot(provider)).state == CircuitState.CLOSED
        await cb.record_failure(provider, ProviderTimeoutError(provider))
        assert (await cb.get_snapshot(provider)).state == CircuitState.OPEN
        assert (await cb.allow_request(provider))[0] is False
        await cb.reset(provider)
        assert (await cb.get_snapshot(provider)).state == CircuitState.CLOSED
    finally:
        # Clean up test keys from Redis.
        keys = await client.keys(f"{prefix}:*")
        if keys:
            await client.delete(*keys)
        await client.aclose()
