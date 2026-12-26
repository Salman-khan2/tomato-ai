"""Tests for distributed sliding-window per-API-key RPM rate limiting (M3)."""

from __future__ import annotations

import asyncio
import math
import os
import uuid

import httpx
import pytest

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base
from app.main import create_app
from app.middleware.rate_limit import SlidingWindowRateLimiter
from app.providers.registry import ProviderRegistry
from tests.conftest import StubProvider, seed_team_and_key


class FakeEvalRedis:
    """In-memory sorted-set simulator executing the sliding-window script atomically."""

    def __init__(self) -> None:
        self._zsets: dict[str, list[tuple[int, str]]] = {}
        self._lock = asyncio.Lock()
        self.fail_next = False

    async def eval(self, _script: str, _numkeys: int, key: str, now_ms: str, window_ms: str, limit: str, member: str):
        if self.fail_next:
            raise ConnectionError("Simulated Redis outage")
        async with self._lock:
            now = int(now_ms)
            window = int(window_ms)
            max_req = int(limit)
            cutoff = now - window
            entries = [(ts, m) for ts, m in self._zsets.get(key, []) if ts > cutoff]
            if len(entries) < max_req:
                entries.append((now, member))
                self._zsets[key] = entries
                return [1, max_req - len(entries), window]
            self._zsets[key] = entries
            oldest_ts = min(ts for ts, _ in entries)
            retry_ms = max(1000, math.ceil(oldest_ts + window - now))
            return [0, 0, retry_ms]


async def test_concurrent_rate_limiting_enforced_accurately():
    redis = FakeEvalRedis()
    limiter = SlidingWindowRateLimiter(redis, enabled=True, window_seconds=60)
    key_a = uuid.uuid4()
    key_b = uuid.uuid4()

    results = await asyncio.gather(
        *[limiter.check_and_consume(key_a, rpm_limit=3) for _ in range(10)]
    )
    allowed_count = sum(1 for r in results if r.allowed)
    denied_count = sum(1 for r in results if not r.allowed)
    assert allowed_count == 3
    assert denied_count == 7
    assert all(r.retry_after_seconds >= 1 for r in results if not r.allowed)

    # Different key remains completely isolated.
    other = await limiter.check_and_consume(key_b, rpm_limit=3)
    assert other.allowed is True
    assert other.remaining == 2


async def test_rate_limiter_fails_open_on_redis_outage():
    redis = FakeEvalRedis()
    redis.fail_next = True
    limiter = SlidingWindowRateLimiter(redis, enabled=True)
    res = await limiter.check_and_consume(uuid.uuid4(), rpm_limit=1)
    assert res.allowed is True
    assert res.redis_available is False


async def test_http_429_rate_limit_and_revoked_key_behavior(tmp_path):
    db_file = tmp_path / "rl_http.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="m3-rl-secret-key",
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    fake_redis = FakeEvalRedis()

    class _RedisWrapper:
        client = fake_redis

        async def check_health(self):
            return True, "ok"

        async def close(self):
            return None

    registry = ProviderRegistry({"openai": StubProvider("openai", "gpt-5.4-mini")})
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_RedisWrapper(),  # type: ignore[arg-type]
        provider_registry=registry,
    )

    active_key = "tmt_aaaa1111_rl_active_key_value"
    revoked_key = "tmt_bbbb2222_rl_revoked_key_value"
    async with db.session_factory() as session:
        team, api_key = await seed_team_and_key(session, slug="rl-http", raw_key=active_key)
        api_key.rpm_limit = 2
        from app.core.models import ApiKey
        import hashlib
        session.add(
            ApiKey(
                id=uuid.uuid4(),
                team_id=team.id,
                name="revoked",
                key_prefix=revoked_key[:12],
                key_hash=hashlib.sha256(revoked_key.encode()).hexdigest(),
                is_active=False,
                rpm_limit=1,
            )
        )
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Revoked key must get 401 and never consume rate limit.
        rev_resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {revoked_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert rev_resp.status_code == 401

        for _ in range(2):
            ok = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {active_key}"},
                json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert ok.status_code == 200

        blocked = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {active_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "rate_limit_exceeded"
        assert blocked.json()["error"]["type"] == "rate_limit_error"
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.headers["X-RateLimit-Limit"] == "2"
        assert blocked.headers["X-RateLimit-Remaining"] == "0"

    await db.dispose()


async def test_real_redis_rate_limiter():
    """Live Redis sliding-window integration test (auto-skipped if Redis is unreachable)."""
    import redis.asyncio as aioredis

    redis_url = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/0")
    client = aioredis.from_url(redis_url, socket_connect_timeout=1.0, socket_timeout=1.0)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Live Redis not reachable at {redis_url}: {type(exc).__name__}")

    prefix = f"tomato:test:rl:{uuid.uuid4().hex[:8]}"
    limiter = SlidingWindowRateLimiter(client, key_prefix=prefix, window_seconds=60)
    key_id = uuid.uuid4()
    try:
        assert (await limiter.check_and_consume(key_id, rpm_limit=2)).allowed is True
        assert (await limiter.check_and_consume(key_id, rpm_limit=2)).allowed is True
        blocked = await limiter.check_and_consume(key_id, rpm_limit=2)
        assert blocked.allowed is False
        assert blocked.retry_after_seconds >= 1
    finally:
        await client.delete(f"{prefix}:{key_id}")
        await client.aclose()
