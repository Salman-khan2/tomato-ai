"""Tests for /api/eval/* hooks, Swagger BearerAuth OpenAPI scheme, and MODEL_PRICING_JSON."""

from __future__ import annotations

import hashlib
import json
import logging
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.accounting.pricing import PricingRegistry
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import ApiKey, Base, BudgetReservation, TeamPolicy, UsageRecord
from app.main import create_app
from app.providers.registry import ProviderRegistry
from tests.conftest import FakeRedisManager, StubProvider


def _make_app(tmp_path: Path, *, eval_mode: bool, pricing_json: str = ""):
    db_file = tmp_path / f"eval_{eval_mode}_{abs(hash(pricing_json))}.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://localhost:6379/0",
        secret_key="test-secret-key-value",
        openai_model="gpt-5.4-mini",
        gemini_model="gemini-3.5-flash-lite",
        tomato_eval_mode=eval_mode,
        model_pricing_json=pricing_json,
    )
    db = DatabaseManager(settings)
    openai_stub = StubProvider("openai", "gpt-5.4-mini")
    gemini_stub = StubProvider("gemini", "gemini-3.5-flash-lite")
    registry = ProviderRegistry({"openai": openai_stub, "gemini": gemini_stub})
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=FakeRedisManager(healthy=True),  # type: ignore[arg-type]
        provider_registry=registry,
    )
    return app, db, openai_stub, gemini_stub


@pytest.mark.asyncio
async def test_eval_hooks_disabled_return_404(tmp_path: Path) -> None:
    app, db, _, _ = _make_app(tmp_path, eval_mode=False)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/eval/providers")).status_code == 404
        assert (await client.post("/api/eval/team", json={"rpm": 10})).status_code == 404
    await db.dispose()


@pytest.mark.asyncio
async def test_eval_hooks_enabled_create_team_auth_hash_only_and_no_key_in_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app, db, _, _ = _make_app(tmp_path, eval_mode=True)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    caplog.set_level(logging.INFO)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        prov_resp = await client.get("/api/eval/providers")
        assert prov_resp.status_code == 200
        providers = prov_resp.json()["providers"]
        assert providers == ["openai", "gemini"]

        team_resp = await client.post(
            "/api/eval/team",
            json={"rpm": 15, "budget_inr": 0, "blocked_topics": ["secret merger"]},
        )
        assert team_resp.status_code == 201
        raw_key = team_resp.json()["api_key"]
        assert raw_key.startswith("tmt_")
        # Raw API key must NEVER appear in logs.
        assert raw_key not in caplog.text

        # Verify only SHA-256 hash is stored in DB.
        async with db.session_factory() as session:
            key_row = (await session.execute(select(ApiKey))).scalar_one()
            assert key_row.key_hash == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
            assert raw_key not in key_row.key_hash
            policy = (await session.execute(select(TeamPolicy))).scalar_one()
            assert policy.rpm_limit == 15
            assert policy.blocked_topics == ["secret merger"]

        # Key authenticates and works with X-Tomato-Chaos using provider name from /api/eval/providers.
        chat = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {raw_key}",
                "X-Tomato-Chaos": f"fail-provider={providers[0]}",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert chat.status_code == 200
        assert chat.headers["X-Tomato-Provider"] == providers[1]
        assert chat.headers["X-Tomato-Fallback-Used"] == "true"

    await db.dispose()


@pytest.mark.asyncio
async def test_openapi_exposes_http_bearer_security_scheme(tmp_path: Path) -> None:
    app, db, _, _ = _make_app(tmp_path, eval_mode=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        schema = (await client.get("/openapi.json")).json()
    schemes = schema.get("components", {}).get("securitySchemes", {})
    assert "BearerAuth" in schemes
    assert schemes["BearerAuth"]["type"] == "http"
    assert schemes["BearerAuth"]["scheme"] == "bearer"
    chat_sec = schema["paths"]["/v1/chat/completions"]["post"].get("security", [])
    assert {"BearerAuth": []} in chat_sec
    await db.dispose()


def test_pricing_registry_handles_single_quoted_compose_env() -> None:
    raw = (
        '\'{"openai/gpt-5.4-mini":{"input_per_1m_inr":"10.00",'
        '"output_per_1m_inr":"20.00","source":"test_fixture","verified":true}}\''
    )
    reg = PricingRegistry.from_json(raw)
    calc = reg.calculate_cost(
        provider="openai",
        model="gpt-5.4-mini",
        input_tokens=100_000,
        output_tokens=50_000,
    )
    # 0.1M * 10 + 0.05M * 20 = 1.0 + 1.0 = 2.000000 INR
    assert calc.cost_inr == Decimal("2.000000")
    assert calc.pricing_status == "configured"


@pytest.mark.asyncio
async def test_missing_vs_configured_pricing_for_auto_with_inr_budget(tmp_path: Path) -> None:
    # 1. Missing pricing blocks budget-enabled request with 503 listing both candidates.
    app_missing, db_missing, _, _ = _make_app(tmp_path, eval_mode=True, pricing_json="")
    async with db_missing.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_missing), base_url="http://test"
    ) as client:
        key = (await client.post("/api/eval/team", json={"budget_inr": 50})).json()["api_key"]
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 503
        msg = resp.json()["error"]["message"]
        assert "pricing" in msg.lower()
        assert "openai/gpt-5.4-mini" in msg
        assert "gemini/gemini-3.5-flash-lite" in msg
    await db_missing.dispose()

    # 2. Configured pricing allows auto routing, reserves max INR, and reconciles consistently.
    pricing = json.dumps(
        {
            "openai/gpt-5.4-mini": {
                "input_per_1m_inr": "10.00",
                "output_per_1m_inr": "40.00",
                "source": "unit_test_fixture",
                "verified": True,
            },
            "gemini/gemini-3.5-flash-lite": {
                "input_per_1m_inr": "8.00",
                "output_per_1m_inr": "30.00",
                "source": "unit_test_fixture",
                "verified": True,
            },
        }
    )
    app_ok, db_ok, _, _ = _make_app(tmp_path, eval_mode=True, pricing_json=pricing)
    async with db_ok.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_ok), base_url="http://test"
    ) as client:
        key = (await client.post("/api/eval/team", json={"budget_inr": 50})).json()["api_key"]
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 200
        async with db_ok.session_factory() as session:
            usage = (await session.execute(select(UsageRecord))).scalar_one()
            res = (await session.execute(select(BudgetReservation))).scalar_one()
            # Stub returns prompt_tokens=10, completion_tokens=6 -> (10*10 + 6*40)/1e6 = 0.000340 INR
            assert usage.cost_inr == Decimal("0.000340")
            assert usage.pricing_status == "configured"
            assert res.status == "reconciled"
            assert res.actual_inr == usage.cost_inr
    await db_ok.dispose()


@pytest.mark.asyncio
async def test_default_pricing_supports_auto_budget_reservation_and_gemini_fallback(
    tmp_path: Path,
) -> None:
    from app.accounting.pricing import DEFAULT_MODEL_PRICING_JSON

    # Use default pricing directly (exact Decimal values for Dec 2026 USD->INR 92.80).
    app, db, _, _ = _make_app(tmp_path, eval_mode=True, pricing_json=DEFAULT_MODEL_PRICING_JSON)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        key = (await client.post("/api/eval/team", json={"budget_inr": 100})).json()["api_key"]

        # Fallback from openai/gpt-5.4-mini -> gemini/gemini-3.5-flash-lite via chaos hook.
        resp = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "X-Tomato-Chaos": "fail-provider=openai",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "gemini"
        assert resp.headers["X-Tomato-Model"] == "gemini-3.5-flash-lite"
        assert resp.headers["X-Tomato-Fallback-Used"] == "true"

        async with db.session_factory() as session:
            usage = (await session.execute(select(UsageRecord))).scalar_one()
            res = (await session.execute(select(BudgetReservation))).scalar_one()
            # gemini-3.5-flash-lite: 27.84 in / 232.00 out per 1M INR
            # Stub returns prompt_tokens=10, completion_tokens=6 -> (10*27.84 + 6*232.00)/1e6 = 0.0016704 -> 0.001670 INR
            assert usage.provider == "gemini"
            assert usage.model == "gemini-3.5-flash-lite"
            assert usage.cost_inr == Decimal("0.001670")
            assert usage.pricing_status == "configured"
            assert res.status == "reconciled"
            assert res.actual_inr == usage.cost_inr

        # Direct openai/gpt-5.4-mini routing uses verified default pricing: 69.60 in / 417.60 out per 1M INR.
        # Stub returns prompt_tokens=10, completion_tokens=6 -> (10*69.60 + 6*417.60)/1e6 = 0.0032016 -> 0.003202 INR
        resp_oa = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello OpenAI"}]},
        )
        assert resp_oa.status_code == 200
        assert resp_oa.headers["X-Tomato-Provider"] == "openai"
        assert resp_oa.headers["X-Tomato-Model"] == "gpt-5.4-mini"

        async with db.session_factory() as session:
            oa_usage = (
                await session.execute(select(UsageRecord).where(UsageRecord.provider == "openai"))
            ).scalar_one()
            assert oa_usage.model == "gpt-5.4-mini"
            assert oa_usage.cost_inr == Decimal("0.003202")
            assert oa_usage.pricing_status == "configured"
    await db.dispose()
