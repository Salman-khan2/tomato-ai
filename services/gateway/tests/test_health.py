"""Tests for /health, /health/ready, database, and Redis connectivity."""

from __future__ import annotations


async def test_health_endpoint(gateway_env):
    resp = await gateway_env.client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "tomato-gateway"
    assert "openai" in body["providers"]
    assert "gemini" in body["providers"]
    # Secrets must never appear in health payloads.
    assert "api_key" not in str(body).lower()


async def test_readiness_endpoint_healthy(gateway_env):
    resp = await gateway_env.client.get("/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "ok"


async def test_readiness_endpoint_degraded_when_redis_down(gateway_env):
    gateway_env.redis.healthy = False
    resp = await gateway_env.client.get("/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["database"]["status"] == "ok"
    assert body["checks"]["redis"]["status"] == "error"


async def test_database_connectivity_helper(gateway_env):
    ok, detail = await gateway_env.db.check_health()
    assert ok is True
    assert detail == "ok"


async def test_readiness_returns_503_when_schema_not_migrated(tmp_path):
    import httpx
    from app.core.config import Settings
    from app.core.database import DatabaseManager
    from app.main import create_app
    from app.providers.registry import ProviderRegistry
    from tests.conftest import FakeRedisManager

    db_file = tmp_path / "empty_unmigrated.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="test-secret-key-value",
    )
    db = DatabaseManager(settings)
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=FakeRedisManager(healthy=True),  # type: ignore[arg-type]
        provider_registry=ProviderRegistry({}),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Liveness stays 200.
        assert (await client.get("/health")).status_code == 200
        # Readiness MUST fail closed with 503 when tables are missing.
        ready = await client.get("/health/ready")
        assert ready.status_code == 503
        body = ready.json()
        assert body["status"] == "degraded"
        assert "schema_not_migrated" in body["checks"]["database"]["detail"]
    await db.dispose()
