"""M2 Final Requirements Audit tests: chaos hook, Retry-After, 4xx/5xx matrix, SSE no-splice."""

from __future__ import annotations

import json

import httpx
import openai
import pytest

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base
from app.main import create_app
from app.providers.base import ProviderRateLimitError, ProviderTimeoutError, ProviderUpstreamError
from app.providers.openai_provider import map_openai_exception
from app.providers.registry import ProviderRegistry
from app.routing.circuit_breaker import CircuitState, RedisCircuitBreaker
from app.routing.policies import RoutingPolicy
from app.routing.resilience import ResilientExecutor
from app.routing.selector import SelectionResult
from tests.conftest import seed_team_and_key
from tests.test_circuit_breaker import FakeAsyncRedis
from tests.test_resilience import FlakyProvider


async def _build_app(tmp_path, *, environment: str = "test", openai_provider=None, gemini_provider=None):
    db_file = tmp_path / f"audit_{environment}.db"
    settings = Settings(
        environment=environment,
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="audit-test-secret-key",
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

    registry = ProviderRegistry(
        {
            "openai": openai_provider or FlakyProvider("openai", "gpt-5.4-mini"),
            "gemini": gemini_provider or FlakyProvider("gemini", "gemini-3.5-flash-lite"),
        }
    )
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_RedisWrapper(),  # type: ignore[arg-type]
        provider_registry=registry,
    )
    return app, db, fake_redis


async def test_chaos_hook_requires_auth_and_preserves_breaker(tmp_path):
    openai_p = FlakyProvider("openai", "gpt-5.4-mini")
    gemini_p = FlakyProvider("gemini", "gemini-3.5-flash-lite")
    app, db, _ = await _build_app(tmp_path, openai_provider=openai_p, gemini_provider=gemini_p)
    raw_key = "tmt_11223344_chaos_audit_secret_token"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="chaos-team", raw_key=raw_key, default_provider="openai")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Must NOT bypass authentication.
        unauth = await client.post(
            "/v1/chat/completions",
            headers={"X-Tomato-Chaos": "fail-provider=openai"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert unauth.status_code == 401

        # Authenticated request fails over to gemini without touching openai or breaker.
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Tomato-Chaos": "fail-provider=openai",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "gemini"
        assert resp.headers["X-Tomato-Fallback-Used"] == "true"
        assert resp.headers["X-Tomato-Chaos-Triggered"] == "fail-provider=openai"
        assert openai_p.call_count == 0

        # Circuit breaker for openai MUST remain closed with 0 failures.
        status_body = (await client.get("/health/routing")).json()
        assert status_body["providers"]["openai"]["circuit_breaker"]["state"] == "closed"
        assert status_body["providers"]["openai"]["circuit_breaker"]["failure_count"] == 0

        # Subsequent request without chaos header goes straight back to openai.
        normal = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert normal.status_code == 200
        assert normal.headers["X-Tomato-Provider"] == "openai"
        assert normal.headers["X-Tomato-Fallback-Used"] == "false"

        # Chaos hook also works for SSE streaming before first chunk.
        stream_resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Tomato-Chaos": "fail-provider=openai",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert stream_resp.status_code == 200
        assert stream_resp.headers["X-Tomato-Provider"] == "gemini"
        assert stream_resp.headers["X-Tomato-Fallback-Used"] == "true"

    await db.dispose()


async def test_chaos_hook_disabled_in_production(tmp_path):
    openai_p = FlakyProvider("openai", "gpt-5.4-mini")
    app, db, _ = await _build_app(tmp_path, environment="production", openai_provider=openai_p)
    raw_key = "tmt_55667788_prod_audit_secret_token"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="prod-team", raw_key=raw_key, default_provider="openai")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Tomato-Chaos": "fail-provider=openai",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "openai"
        assert "X-Tomato-Chaos-Triggered" not in resp.headers

    await db.dispose()


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: ProviderRateLimitError("openai", retry_after_seconds=0.05),
        lambda: ProviderUpstreamError("openai", status_code=500),
        lambda: ProviderUpstreamError("openai", status_code=502),
        lambda: ProviderUpstreamError("openai", status_code=503),
        lambda: ProviderUpstreamError("openai", status_code=504),
        lambda: ProviderTimeoutError("openai"),
    ],
)
async def test_retryable_status_codes_fall_back_to_secondary(error_factory):
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=5)
    delays: list[float] = []

    async def _sleep(d: float) -> None:
        delays.append(d)

    executor = ResilientExecutor(
        cb, max_retries=1, base_delay_seconds=0.01, max_delay_seconds=0.2, sleep_fn=_sleep, rng_fn=lambda: 1.0
    )
    primary = FlakyProvider("openai", "gpt-5.4-mini", failures=[error_factory(), error_factory()])
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    result = await executor.execute_chat_completion(
        [SelectionResult(primary, "gpt-5.4-mini", "p"), SelectionResult(secondary, "gemini-3.5-flash-lite", "f")],
        {"messages": [{"role": "user", "content": "hi"}]},
        policy=RoutingPolicy.DEFAULT,
    )
    assert result.provider_name == "gemini"
    assert result.fallback_used is True
    assert primary.call_count == 2
    assert len(delays) == 1


@pytest.mark.parametrize("status_code", [400, 404, 422])
async def test_non_retryable_4xx_errors_do_not_retry_or_failover(status_code: int):
    cb = RedisCircuitBreaker(FakeAsyncRedis(), failure_threshold=1)
    executor = ResilientExecutor(cb, max_retries=2, base_delay_seconds=0.0)
    primary = FlakyProvider("openai", "gpt-5.4-mini", failures=[ProviderUpstreamError("openai", status_code=status_code)])
    secondary = FlakyProvider("gemini", "gemini-3.5-flash-lite")

    with pytest.raises(ProviderUpstreamError) as exc_info:
        await executor.execute_chat_completion(
            [SelectionResult(primary, "gpt-5.4-mini", "p"), SelectionResult(secondary, "gemini-3.5-flash-lite", "f")],
            {"messages": [{"role": "user", "content": "hi"}]},
            policy=RoutingPolicy.DEFAULT,
        )
    assert exc_info.value.status_code == status_code
    assert primary.call_count == 1
    assert secondary.call_count == 0
    assert (await cb.get_snapshot("openai")).state == CircuitState.CLOSED


def test_map_openai_exception_captures_retry_after():
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(429, headers={"Retry-After": "12"}, request=req)
    mapped = map_openai_exception("openai", openai.RateLimitError("limited", response=resp, body=None))
    assert isinstance(mapped, ProviderRateLimitError)
    assert mapped.retry_after_seconds == 12.0


async def test_rate_limit_retry_after_propagated_on_http_response(tmp_path):
    openai_p = FlakyProvider("openai", "gpt-5.4-mini", failures=[ProviderRateLimitError("openai", retry_after_seconds=9)])
    gemini_p = FlakyProvider("gemini", "gemini-3.5-flash-lite")
    app, db, _ = await _build_app(tmp_path, openai_provider=openai_p, gemini_provider=gemini_p)
    raw_key = "tmt_99887766_rl_audit_token"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="rl-team", raw_key=raw_key, default_provider="openai")
        # Pin to openai_only so 429 returns directly to client with Retry-After header.
        from sqlalchemy import select
        from app.core.models import TeamPolicy
        pol = (await session.execute(select(TeamPolicy))).scalar_one()
        pol.routing_policy = "openai_only"
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "9"

    await db.dispose()


async def test_http_sse_mid_stream_error_emits_error_event_without_splicing(tmp_path):
    openai_p = FlakyProvider("openai", "gpt-5.4-mini", stream_fail_after_chunks=1)
    gemini_p = FlakyProvider("gemini", "gemini-3.5-flash-lite")
    app, db, _ = await _build_app(tmp_path, openai_provider=openai_p, gemini_provider=gemini_p)
    raw_key = "tmt_44332211_sse_audit_token"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="sse-team", raw_key=raw_key, default_provider="openai")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "openai"
        events = [line[6:] for line in resp.text.splitlines() if line.startswith("data: ")]
        assert events[-1] == "[DONE]"
        assert json.loads(events[0])["choices"][0]["delta"]["content"] == "chunk1:openai"
        assert json.loads(events[1])["error"]["code"] == "provider_timeout"
        assert gemini_p.call_count == 0

    await db.dispose()
