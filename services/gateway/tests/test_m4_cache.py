"""Comprehensive automated tests for M4 Semantic Caching."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.cache.eligibility import evaluate_request_eligibility, is_response_cacheable
from app.cache.embeddings import EmbeddingError, EmbeddingResult, EmbeddingService
from app.cache.store import SemanticCacheStore
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base, CacheMetrics, SemanticCacheEntry, TeamPolicy, UsageRecord
from app.main import create_app
from app.providers.registry import ProviderRegistry
from tests.conftest import StubProvider, seed_team_and_key
from tests.test_resilience import FlakyProvider

TEST_PRICING = json.dumps(
    {
        "openai/gpt-5.4-mini": {
            "input_per_1m_inr": "100.00",
            "output_per_1m_inr": "200.00",
            "source": "cache_test_fixture",
            "verified": True,
        }
    }
)


class DeterministicEmbeddings(EmbeddingService):
    """Stub embedding service returning deterministic 4-dim unit vectors by keyword."""

    def __init__(self, *, model: str = "stub-embed-v1", fail: bool = False) -> None:
        super().__init__(api_key="stub", model=model, dimensions=4)
        self.fail = fail
        self.calls = 0

    @property
    def is_configured(self) -> bool:
        return True

    async def embed(self, text: str) -> EmbeddingResult:
        self.calls += 1
        if self.fail:
            raise EmbeddingError("Simulated embedding outage")
        low = text.lower()
        if "refund" in low or "money back" in low:
            vec = [0.99, 0.14, 0.0, 0.0]
        elif "weather" in low:
            vec = [0.0, 0.0, 1.0, 0.0]
        else:
            vec = [0.0, 1.0, 0.0, 0.0]
        return EmbeddingResult(vector=vec, model=self.model, dimensions=4)


async def _make_cache_app(tmp_path, name: str, *, embeddings=None, openai_provider=None, pricing_json: str = TEST_PRICING):
    db_file = tmp_path / name
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        secret_key="m4-cache-secret",
        model_pricing_json=pricing_json,
        embedding_dimensions=4,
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

    emb = embeddings or DeterministicEmbeddings()
    provider = openai_provider or StubProvider("openai", "gpt-5.4-mini")
    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=_StubRedis(),  # type: ignore[arg-type]
        provider_registry=ProviderRegistry({"openai": provider}),
        embedding_service=emb,
    )
    return app, db, emb, provider


async def test_embedding_service_generation_and_dim_mismatch():
    fake_client = SimpleNamespace(
        embeddings=SimpleNamespace(
            create=AsyncMock(return_value=SimpleNamespace(data=[SimpleNamespace(embedding=[3.0, 4.0])]))
        ),
        close=AsyncMock(),
    )
    svc = EmbeddingService(api_key="k", model="text-embedding-3-small", dimensions=2, client=fake_client)
    res = await svc.embed("hello")
    assert res.dimensions == 2
    assert res.vector == pytest.approx([0.6, 0.8])

    bad = EmbeddingService(api_key="k", model="text-embedding-3-small", dimensions=4, client=fake_client)
    with pytest.raises(EmbeddingError):
        await bad.embed("hello")


def test_eligibility_exclusions_and_fingerprint_compatibility():
    # Tool call excluded.
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "hi"}], "tools": [{"type": "function"}]}
    ).eligible
    # PII excluded (email, phone, API key).
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "Contact alice@example.com"}]}
    ).eligible
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "Call +91 98765 43210"}]}
    ).eligible
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "key sk-1234567890abcdef"}]}
    ).eligible
    # Header bypass & high temperature excluded.
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
        headers={"X-Tomato-No-Cache": "true"},
    ).eligible
    assert not evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "hi"}], "temperature": 1.5}
    ).eligible

    # Fingerprints differ when generation config or prompt version changes.
    e1 = evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "What is refund policy?"}], "temperature": 0.0},
        prompt_version="v1",
    )
    e2 = evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "What is refund policy?"}], "temperature": 0.7},
        prompt_version="v1",
    )
    e3 = evaluate_request_eligibility(
        {"model": "auto", "messages": [{"role": "user", "content": "What is refund policy?"}], "temperature": 0.0},
        prompt_version="v2",
    )
    assert e1.eligible and e2.eligible and e3.eligible
    assert e1.request_fingerprint != e2.request_fingerprint
    assert e1.request_fingerprint != e3.request_fingerprint

    # Failed / tool-call / PII responses rejected.
    assert not is_response_cacheable({"choices": [{"finish_reason": "content_filter", "message": {"content": "x"}}]})[0]
    assert not is_response_cacheable(
        {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{"id": "1"}]}}]}
    )[0]
    assert not is_response_cacheable(
        {"choices": [{"finish_reason": "stop", "message": {"content": "email me at bob@corp.com"}}]}
    )[0]


async def test_cache_hit_bypasses_budget_provider_and_usage_records(tmp_path):
    app, db, _emb, provider = await _make_cache_app(tmp_path, "hit_bypass.db")
    raw_key = "tmt_1111aaaa_cache_hit"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="cache-team", raw_key=raw_key, default_provider="openai")
        pol = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team.id))).scalar_one()
        pol.monthly_token_budget = 200  # Only 1 uncached request fits!
        pol.budget_inr = Decimal("10.00")
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Miss -> hits provider, creates 1 UsageRecord, stores cache entry.
        r1 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund policy?"}], "max_tokens": 50},
        )
        assert r1.status_code == 200
        assert r1.headers["X-Tomato-Cache"] == "MISS"
        assert len(provider.calls) == 1

        # 2. Semantically similar query -> HIT! Bypasses provider & budget & usage_records.
        r2 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "how to get money back?"}], "max_tokens": 50},
        )
        assert r2.status_code == 200
        assert r2.headers["X-Tomato-Cache"] == "HIT"
        assert float(r2.headers["X-Tomato-Cache-Similarity"]) >= 0.92
        assert len(provider.calls) == 1  # ZERO extra provider calls.

        # 3. Different topic -> MISS -> blocked by budget or new call (proving hit didn't double-charge).
        r3 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "weather today"}], "max_tokens": 50},
        )
        assert r3.status_code == 200
        assert r3.headers["X-Tomato-Cache"] == "MISS"

    async with db.session_factory() as session:
        usage_rows = (await session.execute(select(UsageRecord))).scalars().all()
        assert len(usage_rows) == 2  # Cache HIT created ZERO usage_records.
        metrics = (await session.execute(select(CacheMetrics))).scalar_one()
        assert metrics.lookups == 3
        assert metrics.hits == 1
        assert metrics.misses == 2
        assert metrics.estimated_calls_avoided == 1
    await db.dispose()


async def test_team_isolation_ttl_expiry_and_disabled_cache(tmp_path):
    app, db, _emb, provider = await _make_cache_app(tmp_path, "isolation_ttl.db")
    key_a = "tmt_aaaa1111_team_a_cache"
    key_b = "tmt_bbbb2222_team_b_cache"
    async with db.session_factory() as session:
        team_a, _ = await seed_team_and_key(session, slug="cache-a", raw_key=key_a)
        team_b, _ = await seed_team_and_key(session, slug="cache-b", raw_key=key_b)
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_a = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key_a}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund question"}]},
        )
        assert r_a.headers["X-Tomato-Cache"] == "MISS"

        # Team B MUST NOT hit Team A's cache entry!
        r_b = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key_b}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund question"}]},
        )
        assert r_b.headers["X-Tomato-Cache"] == "MISS"
        assert len(provider.calls) == 2

        # Expire Team A's entry manually -> next call is a MISS even before cleanup.
        async with db.session_factory() as session:
            entry = (
                await session.execute(
                    select(SemanticCacheEntry).where(SemanticCacheEntry.team_id == team_a.id)
                )
            ).scalar_one()
            entry.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            await session.commit()

        r_a2 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key_a}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund question"}]},
        )
        assert r_a2.headers["X-Tomato-Cache"] == "MISS"

        # Disable cache for Team B -> BYPASS.
        async with db.session_factory() as session:
            pol_b = (await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team_b.id))).scalar_one()
            pol_b.cache_enabled = False
            await session.commit()

        r_b2 = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key_b}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund question"}]},
        )
        assert r_b2.headers["X-Tomato-Cache"] == "BYPASS"

    await db.dispose()


async def test_streaming_cache_replay_and_incomplete_stream_excluded(tmp_path):
    flaky = FlakyProvider("openai", "gpt-5.4-mini", stream_fail_after_chunks=1)
    app, db, _emb, _ = await _make_cache_app(tmp_path, "stream_cache.db", openai_provider=flaky)
    raw_key = "tmt_cccc3333_stream_cache"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="stream-cache", raw_key=raw_key)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Incomplete stream (fails after chunk 1) MUST NOT be cached.
        bad = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund help"}], "stream": True},
        )
        assert bad.status_code == 200
        async with db.session_factory() as session:
            assert len((await session.execute(select(SemanticCacheEntry))).scalars().all()) == 0

        # 2. Complete stream gets cached and replayed cleanly as SSE on next call.
        flaky._stream_fail_after = None
        good = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund help"}], "stream": True},
        )
        assert good.status_code == 200
        assert good.headers["X-Tomato-Cache"] == "MISS"

        replay = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "money back help"}], "stream": True},
        )
        assert replay.status_code == 200
        assert replay.headers["X-Tomato-Cache"] == "HIT"
        assert replay.headers["content-type"].startswith("text/event-stream")
        assert "data: [DONE]" in replay.text

    await db.dispose()


async def test_embedding_failure_falls_through_cleanly(tmp_path):
    emb = DeterministicEmbeddings(fail=True)
    app, db, _, provider = await _make_cache_app(tmp_path, "emb_fail.db", embeddings=emb)
    raw_key = "tmt_dddd4444_emb_fail"
    async with db.session_factory() as session:
        await seed_team_and_key(session, slug="emb-fail", raw_key=raw_key)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "auto", "messages": [{"role": "user", "content": "refund"}]},
        )
        assert resp.status_code == 200
        assert resp.headers["X-Tomato-Cache"] == "BYPASS"
        assert len(provider.calls) == 1
    await db.dispose()


async def test_concurrent_store_and_model_version_isolation(tmp_path):
    db_file = tmp_path / "conc_store.db"
    settings = Settings(environment="test", database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}", secret_key="m4-test-secret-key")
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    store = SemanticCacheStore(db.session_factory, default_ttl_seconds=60)
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="conc-cache", raw_key="tmt_eeee5555_cc")

    vec = [1.0, 0.0, 0.0, 0.0]
    ids = await asyncio.gather(
        *[
            store.store(
                team_id=team.id,
                embedding=vec,
                embedding_model="embed-v1",
                embedding_dim=4,
                request_fingerprint="fp-1",
                model="gpt-5.4-mini",
                generation_config={},
                cached_response={"choices": [{"message": {"role": "assistant", "content": f"v{i}"}, "finish_reason": "stop"}]},
                cache_metadata={"estimated_cost_inr": "0.01"},
            )
            for i in range(4)
        ]
    )
    assert len(set(ids)) == 1

    # Different embedding_model MUST NOT match (safe model migration).
    miss = await store.lookup(
        team_id=team.id,
        embedding=vec,
        embedding_model="embed-v2",
        embedding_dim=4,
        request_fingerprint="fp-1",
        similarity_threshold=0.9,
    )
    assert miss is None

    # Invalidation clears team entry.
    assert await store.invalidate_team(team.id) == 1
    await db.dispose()
