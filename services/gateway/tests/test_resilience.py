"""Tests for retries, exponential backoff, cross-provider failover, and streaming safety (M2)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base
from app.main import create_app
from app.providers.base import LLMProvider, ProviderTimeoutError, ProviderUpstreamError
from app.providers.registry import ProviderRegistry
from app.routing.circuit_breaker import CircuitState, RedisCircuitBreaker
from app.routing.policies import RoutingPolicy
from app.routing.resilience import AllProvidersUnavailableError, ResilientExecutor
from app.routing.selector import SelectionResult
from tests.conftest import seed_team_and_key
from tests.test_circuit_breaker import FakeAsyncRedis


class FlakyProvider(LLMProvider):
    """Provider configurable to fail N times, fail mid-stream, or return 400."""

    def __init__(
        self,
        name: str,
        default_model: str,
        *,
        failures: list[Exception] | None = None,
        stream_fail_after_chunks: int | None = None,
    ) -> None:
        self.name = name
        self.default_model = default_model
        self._failures = list(failures or [])
        self._stream_fail_after = stream_fail_after_chunks
        self.call_count = 0

    @property
    def is_configured(self) -> bool:
        return True

    def supports_model(self, model: str) -> bool:
        return model.startswith("gpt-") if self.name == "openai" else model.startswith("gemini-")

    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.call_count += 1
        if self._failures:
            raise self._failures.pop(0)
        return {
            "id": f"chatcmpl-{self.name}",
            "object": "chat.completion",
            "created": 1734790000,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": f"ok:{self.name}"},
                    "finish_reason": "stop",
                }
            ],
        }

    async def stream_chat_completion(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        self.call_count += 1
        if self._failures:
            raise self._failures.pop(0)
        yield {
            "id": f"stream-{self.name}",
            "object": "chat.completion.chunk",
            "created": 1734790000,
            "model": payload["model"],
            "choices": [{"index": 0, "delta": {"content": f"chunk1:{self.name}"}, "finish_reason": None}],
        }
        if self._stream_fail_after == 1:
            raise ProviderTimeoutError(self.name)
        yield {
            "id": f"stream-{self.name}",
            "object": "chat.completion.chunk",
            "created": 1734790000,
            "model": payload["model"],
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }


async def test_retry_with_backoff_recovers_on_transient_error():
    sleep_delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=5)
    executor = ResilientExecutor(
        cb,
        max_retries=2,
        base_delay_seconds=0.1,
        max_delay_seconds=1.0,
        sleep_fn=_fake_sleep,
        rng_fn=lambda: 1.0,
    )
    primary = FlakyProvider(
        "openai",
        "gpt-5.4-mini",
        failures=[ProviderUpstreamError("openai", status_code=503)],
    )
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    result = await executor.execute_chat_completion(
        [
            SelectionResult(primary, "gpt-5.4-mini", "primary"),
            SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
        ],
        {"messages": [{"role": "user", "content": "hi"}]},
        policy=RoutingPolicy.DEFAULT,
    )
    assert result.provider_name == "openai"
    assert result.attempts == 2
    assert result.fallback_used is False
    assert sleep_delays == [0.1]


async def test_no_retry_or_failover_on_400_bad_request():
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=1)
    executor = ResilientExecutor(cb, max_retries=2, base_delay_seconds=0.0)
    primary = FlakyProvider(
        "openai",
        "gpt-5.4-mini",
        failures=[ProviderUpstreamError("openai", message="bad prompt", status_code=400)],
    )
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    with pytest.raises(ProviderUpstreamError) as exc_info:
        await executor.execute_chat_completion(
            [
                SelectionResult(primary, "gpt-5.4-mini", "primary"),
                SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
            ],
            {"messages": [{"role": "user", "content": "hi"}]},
            policy=RoutingPolicy.DEFAULT,
        )
    assert exc_info.value.status_code == 400
    assert primary.call_count == 1
    assert secondary.call_count == 0
    assert (await cb.get_snapshot("openai")).state == CircuitState.CLOSED


async def test_failover_to_secondary_and_all_open_503():
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=1, recovery_timeout_seconds=20)
    executor = ResilientExecutor(cb, max_retries=1, base_delay_seconds=0.0)
    primary = FlakyProvider(
        "openai",
        "gpt-5.4-mini",
        failures=[ProviderTimeoutError("openai"), ProviderTimeoutError("openai")],
    )
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    result = await executor.execute_chat_completion(
        [
            SelectionResult(primary, "gpt-5.4-mini", "primary"),
            SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
        ],
        {"messages": [{"role": "user", "content": "hi"}]},
        policy=RoutingPolicy.DEFAULT,
    )
    assert result.provider_name == "gemini"
    assert result.fallback_used is True
    assert (await cb.get_snapshot("openai")).state == CircuitState.OPEN

    # Now open secondary circuit too -> AllProvidersUnavailableError.
    await cb.record_failure("gemini", ProviderTimeoutError("gemini"))
    with pytest.raises(AllProvidersUnavailableError) as err:
        await executor.execute_chat_completion(
            [
                SelectionResult(primary, "gpt-5.4-mini", "primary"),
                SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
            ],
            {"messages": [{"role": "user", "content": "hi"}]},
            policy=RoutingPolicy.DEFAULT,
        )
    assert err.value.status_code == 503
    assert err.value.retry_after_seconds > 0


async def test_streaming_failover_before_first_chunk():
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=3)
    executor = ResilientExecutor(cb, max_retries=0, base_delay_seconds=0.0)
    primary = FlakyProvider("openai", "gpt-5.4-mini", failures=[ProviderTimeoutError("openai")])
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    stream_exec = await executor.open_stream(
        [
            SelectionResult(primary, "gpt-5.4-mini", "primary"),
            SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
        ],
        {"messages": [{"role": "user", "content": "hi"}], "stream": True},
        policy=RoutingPolicy.DEFAULT,
    )
    assert stream_exec.provider_name == "gemini"
    assert stream_exec.fallback_used is True
    chunks = [c async for c in stream_exec.chunks]
    assert chunks[0]["choices"][0]["delta"]["content"] == "chunk1:gemini"


async def test_streaming_does_not_splice_after_first_chunk():
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=3)
    executor = ResilientExecutor(cb, max_retries=0, base_delay_seconds=0.0)
    primary = FlakyProvider("openai", "gpt-5.4-mini", stream_fail_after_chunks=1)
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    stream_exec = await executor.open_stream(
        [
            SelectionResult(primary, "gpt-5.4-mini", "primary"),
            SelectionResult(secondary, "gemini-3.5-flash-lite", "fallback"),
        ],
        {"messages": [{"role": "user", "content": "hi"}], "stream": True},
        policy=RoutingPolicy.DEFAULT,
    )
    assert stream_exec.provider_name == "openai"

    collected = []
    with pytest.raises(ProviderTimeoutError):
        async for chunk in stream_exec.chunks:
            collected.append(chunk)
    assert len(collected) == 1
    assert secondary.call_count == 0


async def test_gateway_headers_failover_and_routing_status_endpoint(tmp_path):
    db_file = tmp_path / "m2_gw.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="test-secret-key-m2",
        routing_max_retries=0,
        routing_retry_base_delay_seconds=0.0,
        circuit_breaker_failure_threshold=1,
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = FakeAsyncRedis()

    class _RedisWrapper:
        client = fake_redis

        async def check_health(self):
            return True, "ok"

        async def close(self):
            return None

    openai_flaky = FlakyProvider("openai", "gpt-5.4-mini", failures=[ProviderTimeoutError("openai")])
    gemini_ok = FlakyProvider("gemini", "gemini-3.5-flash-lite")
    registry = ProviderRegistry({"openai": openai_flaky, "gemini": gemini_ok})

    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_RedisWrapper(),  # type: ignore[arg-type]
        provider_registry=registry,
    )

    raw_key = "tmt_a1b2c3d4_m2_gateway_test_token"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="m2-team", raw_key=raw_key, default_provider="openai")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "gemini"
        assert resp.headers["X-Tomato-Fallback-Used"] == "true"
        assert resp.headers["X-Tomato-Routing-Policy"] == "default"
        assert resp.headers["X-Tomato-Attempts"] == "2"

        status_resp = await client.get("/health/routing")
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["providers"]["openai"]["circuit_breaker"]["state"] == "open"
        assert status_body["providers"]["gemini"]["circuit_breaker"]["state"] == "closed"
        assert "reliability_first" in status_body["supported_policies"]

        # Mid-stream error emits sanitized SSE error event + [DONE].
        openai_flaky._failures = []
        status_resp_2 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert status_resp_2.status_code == 200
        events = [line[6:] for line in status_resp_2.text.splitlines() if line.startswith("data: ")]
        assert events[-1] == "[DONE]"
        assert json.loads(events[0])["choices"][0]["delta"]["content"] == "chunk1:gemini"

    await db.dispose()
