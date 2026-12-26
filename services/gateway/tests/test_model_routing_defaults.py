"""Regression tests guaranteeing default auto-routing models stay aligned with pricing.

Prevents the mismatch where MODEL_PRICING_JSON uses current models while OPENAI_MODEL /
GEMINI_MODEL (or provider defaults) still resolve to retired model IDs.
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.accounting.pricing import DEFAULT_MODEL_PRICING_JSON, PricingRegistry
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import ApiKey, Base, BudgetReservation, Team, TeamPolicy, UsageRecord
from app.core.security import hash_api_key
from app.main import create_app
from app.providers.registry import ProviderRegistry
from app.routing.policies import DEFAULT_QUALITY_SCORES, RoutingPolicy
from app.routing.selector import ProviderSelector
from tests.conftest import FakeRedisManager, StubProvider

RETIRED_MODELS = {
    "gpt-4o-mini",
    "gpt-4.1-mini",
    "gemini-2.0-flash",
    "openai/gpt-4o-mini",
    "openai/gpt-4.1-mini",
    "gemini/gemini-2.0-flash",
}


def _fresh_default_settings(tmp_path: Path) -> Settings:
    """Construct Settings ignoring any local .env overrides."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'defaults.db').as_posix()}",
        secret_key="test-secret-key-defaults",
        tomato_eval_mode=True,
    )


def test_no_retired_models_in_defaults_or_pricing(tmp_path: Path) -> None:
    cfg = _fresh_default_settings(tmp_path)
    registry = ProviderRegistry.from_settings(cfg)
    pricing = PricingRegistry.from_json(DEFAULT_MODEL_PRICING_JSON)

    provider_models = {name: p.default_model for name, p in registry.all().items()}
    assert provider_models == {
        "openai": "gpt-5.4-mini",
        "gemini": "gemini-3.5-flash-lite",
    }

    # No retired identifiers anywhere in active defaults, pricing keys, or quality scores.
    assert set(provider_models.values()).isdisjoint(RETIRED_MODELS)
    assert set(pricing.all_entries().keys()).isdisjoint(RETIRED_MODELS)
    assert set(DEFAULT_QUALITY_SCORES.keys()).isdisjoint(RETIRED_MODELS)
    assert set(cfg.quality_score_map.keys()).isdisjoint(RETIRED_MODELS)

    # Every candidate returned by model="auto" has a verified pricing entry.
    selector = ProviderSelector(
        registry,
        fallback_provider=cfg.default_provider,
        quality_scores=cfg.quality_score_map,
    )
    for default_provider in ("openai", "gemini"):
        policy, chain = selector.build_candidate_chain(
            "auto",
            team_default_provider=default_provider,
            routing_policy="default",
        )
        assert policy == RoutingPolicy.DEFAULT
        assert len(chain) == 2
        for candidate in chain:
            assert candidate.resolved_model not in RETIRED_MODELS
            entry = pricing.lookup(candidate.provider.name, candidate.resolved_model)
            assert entry is not None, (
                f"Missing pricing for eligible candidate {candidate.provider.name}/{candidate.resolved_model}"
            )
            assert entry.verified is True


@pytest.mark.asyncio
async def test_existing_and_new_teams_route_auto_with_current_models_and_fallback(
    tmp_path: Path,
) -> None:
    cfg = _fresh_default_settings(tmp_path)
    db = DatabaseManager(cfg)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed pre-existing teams with only routing_policy + default_provider (matching real DB schema).
    openai_key = "tmt_legacy_openai_key_0001"
    gemini_key = "tmt_legacy_gemini_key_0002"
    async with db.session_factory() as session:
        t_oa = Team(id=uuid.uuid4(), name="Legacy OpenAI Team", slug="legacy-openai", status="active")
        t_gm = Team(id=uuid.uuid4(), name="Legacy Gemini Team", slug="legacy-gemini", status="active")
        session.add_all(
            [
                t_oa,
                TeamPolicy(
                    team=t_oa,
                    routing_policy="default",
                    default_provider="openai",
                    rpm_limit=60,
                    budget_inr=Decimal("100.00"),
                ),
                ApiKey(
                    team=t_oa,
                    name="legacy-oa",
                    key_prefix="tmt_legacy_oa",
                    key_hash=hash_api_key(openai_key),
                    is_active=True,
                ),
                t_gm,
                TeamPolicy(
                    team=t_gm,
                    routing_policy="default",
                    default_provider="gemini",
                    rpm_limit=5,
                    budget_inr=Decimal("100.00"),
                ),
                ApiKey(
                    team=t_gm,
                    name="legacy-gm",
                    key_prefix="tmt_legacy_gm",
                    key_hash=hash_api_key(gemini_key),
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    registry = ProviderRegistry(
        {
            "openai": StubProvider("openai", cfg.openai_model),
            "gemini": StubProvider("gemini", cfg.gemini_model),
        }
    )
    app = create_app(
        settings=cfg,
        db_manager=db,
        redis_manager=FakeRedisManager(healthy=True),  # type: ignore[arg-type]
        provider_registry=registry,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. Existing team with default_provider="openai" resolves to openai/gpt-5.4-mini.
        r_oa = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {openai_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert r_oa.status_code == 200
        assert r_oa.headers["X-Tomato-Provider"] == "openai"
        assert r_oa.headers["X-Tomato-Model"] == "gpt-5.4-mini"

        # 2. Existing team with default_provider="gemini" resolves to gemini/gemini-3.5-flash-lite.
        r_gm = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gemini_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert r_gm.status_code == 200
        assert r_gm.headers["X-Tomato-Provider"] == "gemini"
        assert r_gm.headers["X-Tomato-Model"] == "gemini-3.5-flash-lite"

        # 3. Newly created team routes auto -> openai/gpt-5.4-mini and falls back to gemini/gemini-3.5-flash-lite.
        new_team_resp = await client.post("/api/eval/team", json={"rpm": 30, "budget_inr": 50})
        assert new_team_resp.status_code == 201
        new_key = new_team_resp.json()["api_key"]

        r_fb = await client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {new_key}",
                "X-Tomato-Chaos": "fail-provider=openai",
            },
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert r_fb.status_code == 200
        assert r_fb.headers["X-Tomato-Provider"] == "gemini"
        assert r_fb.headers["X-Tomato-Model"] == "gemini-3.5-flash-lite"
        assert r_fb.headers["X-Tomato-Fallback-Used"] == "true"

    async with db.session_factory() as session:
        records = (await session.execute(select(UsageRecord))).scalars().all()
        reservations = (await session.execute(select(BudgetReservation))).scalars().all()
        assert len(records) == 3
        assert all(r.model not in RETIRED_MODELS for r in records)
        assert all(r.pricing_status == "configured" for r in records)
        assert all(res.status == "reconciled" for res in reservations)

    await db.dispose()


@pytest.mark.asyncio
async def test_startup_warns_when_provider_model_env_mismatches_pricing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Reproduce the exact live drift: new pricing loaded, stale OPENAI_MODEL/GEMINI_MODEL env overrides.
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'drift.db').as_posix()}",
        secret_key="test-secret-key-drift",
        openai_model="gpt-4o-mini",
        gemini_model="gemini-2.0-flash",
        model_pricing_json=DEFAULT_MODEL_PRICING_JSON,
    )
    db = DatabaseManager(cfg)
    app = create_app(
        settings=cfg,
        db_manager=db,
        redis_manager=FakeRedisManager(healthy=True),  # type: ignore[arg-type]
    )

    caplog.set_level(logging.INFO)
    async with app.router.lifespan_context(app):
        pass

    assert "providers={'openai': 'gpt-4o-mini', 'gemini': 'gemini-2.0-flash'}" in caplog.text
    assert "Active provider default models have NO matching pricing entry" in caplog.text
    assert "gemini/gemini-2.0-flash" in caplog.text
    assert "openai/gpt-4o-mini" in caplog.text
    await db.dispose()
