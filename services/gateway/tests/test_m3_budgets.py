"""Tests for atomic budget reservation, concurrency, reconciliation, release, and recovery (M3)."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.accounting.budgets import BudgetExceededError, BudgetManager
from app.accounting.pricing import PricingRegistry
from app.accounting.tokens import TokenUsage
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base, BudgetReservation, TeamPolicy, UsageRecord
from app.main import create_app
from app.providers.base import ProviderTimeoutError
from app.providers.registry import ProviderRegistry
from tests.conftest import StubProvider, seed_team_and_key
from tests.test_resilience import FlakyProvider

TEST_PRICING_JSON = json.dumps(
    {
        "openai/gpt-5.4-mini": {
            "input_per_1m_inr": "1000.00",
            "output_per_1m_inr": "1000.00",
            "source": "unit_test_fixture",
            "verified": True,
        },
        "gemini/gemini-3.5-flash-lite": {
            "input_per_1m_inr": "500.00",
            "output_per_1m_inr": "500.00",
            "source": "unit_test_fixture",
            "verified": True,
        },
    }
)


async def _setup_db(tmp_path, name: str) -> DatabaseManager:
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}",
        secret_key="m3-budget-secret",
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return db


async def test_concurrent_reservations_prevent_overspending(tmp_path):
    db = await _setup_db(tmp_path, "concurrent_res.db")
    pricing = PricingRegistry.from_json(TEST_PRICING_JSON)
    manager = BudgetManager(db.session_factory, pricing)

    async with db.session_factory() as session:
        team, key = await seed_team_and_key(session, slug="conc-team", raw_key="tmt_11111111_conc")
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.monthly_token_budget = 250  # Only 2 reservations of 100 tokens fit.
        pol.budget_inr = Decimal("100.00")
        await session.commit()

    async def _try_reserve(i: int):
        return await manager.reserve(
            request_id=f"req-conc-{i}",
            team_id=team.id,
            api_key_id=key.id,
            provider="openai",
            model="gpt-5.4-mini",
            estimated_input_tokens=50,
            reserved_output_tokens=50,
        )

    outcomes = await asyncio.gather(*[_try_reserve(i) for i in range(6)], return_exceptions=True)
    succeeded = [o for o in outcomes if not isinstance(o, Exception)]
    rejected = [o for o in outcomes if isinstance(o, BudgetExceededError)]
    assert len(succeeded) == 2
    assert len(rejected) == 4
    await db.dispose()


async def test_team_isolation_and_daily_inr_limit(tmp_path):
    db = await _setup_db(tmp_path, "isolation.db")
    pricing = PricingRegistry.from_json(TEST_PRICING_JSON)
    manager = BudgetManager(db.session_factory, pricing)

    async with db.session_factory() as session:
        team_a, key_a = await seed_team_and_key(session, slug="team-a", raw_key="tmt_aaaa0000_a")
        team_b, key_b = await seed_team_and_key(session, slug="team-b", raw_key="tmt_bbbb0000_b")
        pol_a = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team_a.id))).scalar_one()
        pol_a.daily_spend_limit_inr = Decimal("0.10")
        pol_a.budget_inr = Decimal("10.00")
        await session.commit()

    # Team A reserves 100 tokens @ ₹1000/1M = ₹0.10 -> allowed; second denied by daily limit.
    h1 = await manager.reserve(
        request_id="req-a-1",
        team_id=team_a.id,
        api_key_id=key_a.id,
        provider="openai",
        model="gpt-5.4-mini",
        estimated_input_tokens=50,
        reserved_output_tokens=50,
    )
    with pytest.raises(BudgetExceededError) as exc_info:
        await manager.reserve(
            request_id="req-a-2",
            team_id=team_a.id,
            api_key_id=key_a.id,
            provider="openai",
            model="gpt-5.4-mini",
            estimated_input_tokens=50,
            reserved_output_tokens=50,
        )
    assert exc_info.value.code == "daily_budget_exceeded"

    # Team B is completely unaffected.
    hb = await manager.reserve(
        request_id="req-b-1",
        team_id=team_b.id,
        api_key_id=key_b.id,
        provider="openai",
        model="gpt-5.4-mini",
        estimated_input_tokens=50,
        reserved_output_tokens=50,
    )
    assert hb.team_id == team_b.id

    # Reconciling Team A twice must be idempotent (no double-counting).
    usage = TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30, usage_source="provider")
    await manager.reconcile(h1, provider="openai", model="gpt-5.4-mini", usage=usage)
    await manager.reconcile(h1, provider="openai", model="gpt-5.4-mini", usage=usage)

    async with db.session_factory() as session:
        records = (
            await session.execute(select(UsageRecord).where(UsageRecord.request_id == "req-a-1"))
        ).scalars().all()
        assert len(records) == 1
        assert records[0].cost_inr == Decimal("0.030000")
    await db.dispose()


async def test_stale_reservation_expiry_reclaims_budget(tmp_path):
    db = await _setup_db(tmp_path, "expiry.db")
    pricing = PricingRegistry.from_json(TEST_PRICING_JSON)
    manager = BudgetManager(db.session_factory, pricing, reservation_ttl_seconds=60)

    async with db.session_factory() as session:
        team, key = await seed_team_and_key(session, slug="exp-team", raw_key="tmt_eeee0000_exp")
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.monthly_token_budget = 100
        await session.commit()

    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    await manager.reserve(
        request_id="req-stale",
        team_id=team.id,
        api_key_id=key.id,
        provider="openai",
        model="gpt-5.4-mini",
        estimated_input_tokens=50,
        reserved_output_tokens=50,
        now=past,
    )

    # Next reservation automatically expires stale one and succeeds.
    fresh = await manager.reserve(
        request_id="req-fresh",
        team_id=team.id,
        api_key_id=key.id,
        provider="openai",
        model="gpt-5.4-mini",
        estimated_input_tokens=50,
        reserved_output_tokens=50,
    )
    assert fresh.request_id == "req-fresh"

    async with db.session_factory() as session:
        stale_row = (
            await session.execute(
                select(BudgetReservation).where(BudgetReservation.request_id == "req-stale")
            )
        ).scalar_one()
        assert stale_row.status == "expired"
    await db.dispose()


async def test_gateway_reconciles_releases_failover_and_streaming(tmp_path):
    db_file = tmp_path / "gw_m3.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="m3-gw-secret",
        model_pricing_json=TEST_PRICING_JSON,
        routing_max_retries=0,
        routing_retry_base_delay_seconds=0.0,
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    class _StubRedis:
        async def check_health(self):
            return True, "ok"

        async def close(self):
            return None

    openai_p = FlakyProvider("openai", "gpt-5.4-mini", failures=[ProviderTimeoutError("openai")])
    gemini_p = StubProvider("gemini", "gemini-3.5-flash-lite")
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_StubRedis(),  # type: ignore[arg-type]
        provider_registry=ProviderRegistry({"openai": openai_p, "gemini": gemini_p}),
    )

    raw_key = "tmt_1234abcd_m3_e2e_gw"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="gw-m3", raw_key=raw_key, default_provider="openai")
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.monthly_token_budget = 10000
        pol.budget_inr = Decimal("100.00")
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Failover from OpenAI timeout -> Gemini succeeds; counted ONCE against Gemini.
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 32},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Provider"] == "gemini"
        assert resp.headers["X-Tomato-Usage-Source"] == "provider"
        assert resp.headers["X-Tomato-Fallback-Used"] == "true"

        # 2. Streaming without provider usage chunk -> reconciled as 'estimated' (never 'provider').
        stream_resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert stream_resp.status_code == 200

        # 3. Provider failure releases reservation cleanly.
        openai_p._failures = [ProviderTimeoutError("openai")]
        fail_resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert fail_resp.status_code == 200  # Fell back to gemini!

    async with db.session_factory() as session:
        records = (await session.execute(select(UsageRecord).order_by(UsageRecord.created_at))).scalars().all()
        assert len(records) == 3
        assert records[0].provider == "gemini"
        assert records[0].usage_source == "provider"
        assert records[1].usage_source == "estimated"
        assert records[2].provider == "gemini"
        assert records[2].usage_source == "provider"

        # Now test genuine release when only provider fails.
        openai_p._failures = [ProviderTimeoutError("openai")]
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.routing_policy = "openai_only"
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        err = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 16},
        )
        assert err.status_code == 504

    async with db.session_factory() as session:
        reservations = (await session.execute(select(BudgetReservation))).scalars().all()
        assert any(r.status == "released" for r in reservations)
        assert len((await session.execute(select(UsageRecord))).scalars().all()) == 3

    await db.dispose()
