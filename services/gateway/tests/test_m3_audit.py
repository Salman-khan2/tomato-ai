"""M3 focused financial-safety and concurrency audit tests."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.accounting.budgets import BudgetManager, PricingUnavailableError
from app.accounting.pricing import PricingRegistry
from app.accounting.tokens import TokenUsage
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base, TeamPolicy, UsageRecord
from app.main import create_app
from app.providers.base import LLMProvider
from app.providers.registry import ProviderRegistry
from tests.conftest import StubProvider, seed_team_and_key
from tests.test_m3_rate_limit import FakeEvalRedis

OPENAI_ONLY_PRICING = json.dumps(
    {
        "openai/gpt-5.4-mini": {
            "input_per_1m_inr": "100.00",
            "output_per_1m_inr": "200.00",
            "source": "audit_fixture",
            "verified": True,
        }
    }
)


async def _make_app(tmp_path, name: str, *, pricing_json: str = "", fail_mode: str = "open"):
    db_file = tmp_path / name
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="m3-audit-secret-key",
        model_pricing_json=pricing_json,
        rate_limit_fail_mode=fail_mode,  # type: ignore[arg-type]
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

    class _UsageStreamingProvider(LLMProvider):
        name = "openai"
        default_model = "gpt-5.4-mini"

        @property
        def is_configured(self) -> bool:
            return True

        def supports_model(self, model: str) -> bool:
            return model.startswith("gpt-")

        async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": "chatcmpl-audit",
                "object": "chat.completion",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            }

        async def stream_chat_completion(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
            yield {
                "id": "stream-audit",
                "object": "chat.completion.chunk",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}],
            }
            yield {
                "id": "stream-audit",
                "object": "chat.completion.chunk",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [],
                "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
            }

    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_RedisWrapper(),  # type: ignore[arg-type]
        provider_registry=ProviderRegistry(
            {"openai": _UsageStreamingProvider(), "gemini": StubProvider("gemini", "gemini-3.5-flash-lite")}
        ),
    )
    return app, db, fake_redis


async def test_unconfigured_pricing_rejected_when_inr_budget_enabled(tmp_path):
    # Neither openai nor gemini has pricing configured.
    app, db, _ = await _make_app(tmp_path, "unpriced_block.db", pricing_json="")
    raw_key = "tmt_1111aaaa_unpriced_block"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="budgeted-team", raw_key=raw_key)
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.budget_inr = Decimal("100.00")
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "pricing_unavailable"

    async with db.session_factory() as session:
        assert len((await session.execute(select(UsageRecord))).scalars().all()) == 0
    await db.dispose()


async def test_unconfigured_fallback_candidate_rejected_when_inr_budget_enabled(tmp_path):
    # OpenAI priced, Gemini unpriced -> failover enabled must refuse unsafe cost reservation.
    app, db, _ = await _make_app(tmp_path, "unpriced_fallback.db", pricing_json=OPENAI_ONLY_PRICING)
    raw_key = "tmt_2222bbbb_unpriced_fb"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="fb-budgeted", raw_key=raw_key)
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.daily_spend_limit_inr = Decimal("10.00")
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "pricing_unavailable"

        # Pinning to priced openai_only succeeds cleanly.
        async with db.session_factory() as session:
            pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
            pol.routing_policy = "openai_only"
            await session.commit()

        ok = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert ok.status_code == 200
    await db.dispose()


async def test_unconfigured_pricing_allowed_without_inr_cap_and_never_marked_confirmed(tmp_path):
    app, db, _ = await _make_app(tmp_path, "unpriced_no_cap.db", pricing_json="")
    raw_key = "tmt_3333cccc_nocap"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="nocap-team", raw_key=raw_key)
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.budget_inr = Decimal("0.00")
        pol.daily_spend_limit_inr = None
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200

    async with db.session_factory() as session:
        rec = (await session.execute(select(UsageRecord))).scalar_one()
        assert rec.pricing_status == "unconfigured"
        assert rec.usage_source == "provider"
    await db.dispose()


async def test_rate_limiter_fail_closed_returns_503_and_recovers(tmp_path):
    app, db, fake_redis = await _make_app(tmp_path, "rl_closed.db", fail_mode="closed")
    raw_key = "tmt_4444dddd_rl_closed"
    async with db.session_factory() as session:
        _, api_key = await seed_team_and_key(session, slug="rl-closed", raw_key=raw_key)
        api_key.rpm_limit = 5
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Redis outage -> MUST return 503 service_unavailable (NOT 429 rate_limit_exceeded!).
        fake_redis.fail_next = True
        down = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert down.status_code == 503
        assert down.json()["error"]["code"] == "rate_limiter_unavailable"
        assert int(down.headers["Retry-After"]) >= 1

        # Redis recovers -> normal traffic resumes automatically.
        fake_redis.fail_next = False
        up = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert up.status_code == 200
    await db.dispose()


async def test_streaming_records_provider_usage_when_chunk_present(tmp_path):
    app, db, _ = await _make_app(tmp_path, "stream_usage.db", pricing_json=OPENAI_ONLY_PRICING)
    raw_key = "tmt_5555eeee_stream_usage"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="stream-u", raw_key=raw_key)
        pol = (await session.execute(select(TeamPolicy))).scalar_one()
        pol.routing_policy = "openai_only"
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "openai/gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
        assert resp.status_code == 200

    async with db.session_factory() as session:
        rec = (await session.execute(select(UsageRecord))).scalar_one()
        assert rec.usage_source == "provider"
        assert rec.input_tokens == 15
        assert rec.output_tokens == 5
        assert rec.total_tokens == 20
        assert rec.cost_inr == Decimal("0.002500")
    await db.dispose()


async def test_concurrent_duplicate_reconcile_creates_single_record(tmp_path):
    db_file = tmp_path / "dup_reconcile.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="m3-dup-secret",
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    pricing = PricingRegistry.from_json(OPENAI_ONLY_PRICING)
    manager = BudgetManager(db.session_factory, pricing)

    async with db.session_factory() as session:
        team, key = await seed_team_and_key(session, slug="dup-rec", raw_key="tmt_6666ffff_dup")

    handle = await manager.reserve(
        request_id="req-dup-race",
        team_id=team.id,
        api_key_id=key.id,
        provider="openai",
        model="gpt-5.4-mini",
        estimated_input_tokens=10,
        reserved_output_tokens=10,
    )
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15, usage_source="provider")
    results = await asyncio.gather(
        manager.reconcile(handle, provider="openai", model="gpt-5.4-mini", usage=usage),
        manager.reconcile(handle, provider="openai", model="gpt-5.4-mini", usage=usage),
    )
    assert all(r.total_tokens == 15 for r in results)

    async with db.session_factory() as session:
        rows = (
            await session.execute(select(UsageRecord).where(UsageRecord.request_id == "req-dup-race"))
        ).scalars().all()
        assert len(rows) == 1
    await db.dispose()
