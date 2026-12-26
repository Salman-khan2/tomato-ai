"""Unit & API tests for M7 Trace Worker lifecycle and Control Plane Observability analytics."""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.models import RequestTrace
from services.workers.trace_worker.worker import TraceWorker
from tests.conftest import ControlPlaneEnv


class FakeStreamsRedis:
    """In-memory Redis Streams double supporting consumer group, XACK, XAUTOCLAIM, retries & DLQ."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.pending: dict[str, dict[str, str]] = {}
        self.hashes: dict[str, dict[str, Any]] = {}
        self._seq = 0

    async def xgroup_create(self, stream: str, group: str, id: str = "0", mkstream: bool = True) -> None:
        self.streams.setdefault(stream, [])

    async def xadd(self, stream: str, fields: dict[str, str], **kwargs) -> str:
        self._seq += 1
        msg_id = f"{self._seq}-0"
        self.streams.setdefault(stream, []).append((msg_id, dict(fields)))
        return msg_id

    async def xlen(self, stream: str) -> int:
        return len(self.streams.get(stream, []))

    async def xack(self, stream: str, group: str, msg_id: str) -> int:
        self.pending.pop(msg_id, None)
        return 1

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        bucket = self.hashes.setdefault(key, {})
        bucket[field] = int(bucket.get(field, 0)) + amount
        return bucket[field]

    async def hdel(self, key: str, field: str) -> int:
        bucket = self.hashes.setdefault(key, {})
        return 1 if bucket.pop(field, None) is not None else 0

    async def hset(self, key: str, mapping: dict[str, Any]) -> int:
        self.hashes.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def xautoclaim(self, stream: str, group: str, consumer: str, min_idle_time: int, start_id: str, count: int):
        claimed = []
        for msg_id, fields in self.streams.get(stream, []):
            if msg_id in self.pending:
                claimed.append((msg_id, fields))
                if len(claimed) >= count:
                    break
        return ("0-0", claimed, [])

    async def xreadgroup(self, groupname: str, consumername: str, streams: dict[str, str], count: int, block: int):
        stream = next(iter(streams))
        entries = list(self.streams.get(stream, []))[:count]
        for msg_id, _ in entries:
            self.pending[msg_id] = consumername
        return [(stream, entries)] if entries else []


@pytest.mark.asyncio
async def test_trace_worker_idempotency_retry_dlq_recovery_and_retention(cp_env: ControlPlaneEnv) -> None:
    redis = FakeStreamsRedis()
    worker = TraceWorker(redis, cp_env.db.session_factory, max_retries=2)
    await worker.ensure_group()

    now_iso = datetime.now(timezone.utc).isoformat()
    good_event = {
        "request_id": "req_worker_ok_1",
        "timestamp": now_iso,
        "http_status": 200,
        "status": "success",
        "requested_model": "gpt-5.4-mini",
        "selected_provider": "openai",
        "selected_model": "gpt-5.4-mini",
        "duration_ms": 42.5,
        "total_tokens": 25,
        "usage_source": "provider",
        "cost_inr": "0.001250",
        "pricing_status": "configured",
    }

    # 1. Happy path insert + duplicate retry safety.
    m1 = await redis.xadd("tomato:traces", {"event": json.dumps(good_event)})
    assert await worker.process_message(m1, {"event": json.dumps(good_event)}) == "inserted"
    m2 = await redis.xadd("tomato:traces", {"event": json.dumps(good_event)})
    assert await worker.process_message(m2, {"event": json.dumps(good_event)}) == "duplicate"
    assert worker.processed_count == 1
    assert worker.duplicate_count == 1

    # 2. Malformed event retries once then moves to DLQ.
    bad_id = await redis.xadd("tomato:traces", {"event": "{bad-json"})
    assert await worker.process_message(bad_id, {"event": "{bad-json"}) == "retry"
    assert await worker.process_message(bad_id, {"event": "{bad-json"}) == "dlq"
    assert await redis.xlen("tomato:traces:dlq") == 1

    # 3. Crash/restart recovery via xautoclaim.
    rec_ev = {**good_event, "request_id": "req_worker_recovered"}
    rec_id = await redis.xadd("tomato:traces", {"event": json.dumps(rec_ev)})
    redis.pending[rec_id] = "crashed-worker"
    reclaimed = await worker.reclaim_stale_pending(min_idle_ms=0)
    assert reclaimed >= 1

    # 4. Retention cleanup deletes expired traces only.
    old_ts = datetime.now(timezone.utc) - timedelta(days=45)
    async with cp_env.db.session_factory() as s:
        s.add(
            RequestTrace(
                id=uuid.uuid4(),
                request_id="req_old_trace",
                timestamp=old_ts,
                http_status=200,
                status="success",
                requested_model="gpt-5.4-mini",
            )
        )
        await s.commit()
    deleted = await worker.run_retention_cleanup()
    assert deleted == 1


@pytest.mark.asyncio
async def test_observability_analytics_empty_metrics_and_team_isolation(cp_env: ControlPlaneEnv) -> None:
    t1 = (await cp_env.client.post("/api/teams", json={"name": "Obs Alpha", "default_provider": "openai"})).json()
    t2 = (await cp_env.client.post("/api/teams", json={"name": "Obs Beta", "default_provider": "gemini"})).json()
    t1_id = uuid.UUID(t1["id"])
    t2_id = uuid.UUID(t2["id"])

    # Empty dataset returns safe nulls/zeros with no divide-by-zero.
    empty = (await cp_env.client.get(f"/api/teams/{t1['id']}/observability/summary")).json()
    assert empty["total_requests"] == 0
    assert empty["success_rate_percent"] is None
    assert empty["cache_hit_rate_percent"] is None
    assert empty["total_spend_inr"] is None

    now = datetime.now(timezone.utc)
    async with cp_env.db.session_factory() as s:
        s.add_all(
            [
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_t1_1",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=10),
                    http_status=200,
                    status="success",
                    requested_model="gpt-5.4-mini",
                    selected_provider="openai",
                    selected_model="gpt-5.4-mini",
                    duration_ms=100.0,
                    input_tokens=10,
                    output_tokens=20,
                    total_tokens=30,
                    usage_source="provider",
                    cost_inr=Decimal("0.010000"),
                    pricing_status="configured",
                    cache_outcome="hit",
                    cache_savings_estimate_inr=Decimal("0.010000"),
                ),
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_t1_2",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=5),
                    http_status=503,
                    status="provider_error",
                    requested_model="gemini-3.5-flash-lite",
                    selected_provider="gemini",
                    selected_model="gemini-3.5-flash-lite",
                    fallback_used=True,
                    retry_count=2,
                    duration_ms=500.0,
                    total_tokens=0,
                    usage_source="unavailable",
                    cost_inr=None,
                    pricing_status="unconfigured",
                    cache_outcome="miss",
                ),
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_t2_secret",
                    team_id=t2_id,
                    timestamp=now - timedelta(minutes=2),
                    http_status=200,
                    status="success",
                    requested_model="gemini-3.5-flash-lite",
                    selected_provider="gemini",
                    selected_model="gemini-3.5-flash-lite",
                    duration_ms=150.0,
                ),
            ]
        )
        await s.commit()

    sum_resp = (await cp_env.client.get(f"/api/teams/{t1['id']}/observability/summary")).json()
    assert sum_resp["total_requests"] == 2
    assert sum_resp["successful_requests"] == 1
    assert sum_resp["failed_requests"] == 1
    assert sum_resp["success_rate_percent"] == 50.0
    assert sum_resp["error_rate_percent"] == 50.0
    assert sum_resp["p50_latency_ms"] == 300.0
    assert sum_resp["p95_latency_ms"] == 480.0
    assert sum_resp["cache_hit_rate_percent"] == 50.0
    assert sum_resp["fallback_count"] == 1
    assert sum_resp["retry_count"] == 2
    assert Decimal(sum_resp["total_spend_inr"]) == Decimal("0.010000")
    assert sum_resp["unconfigured_pricing_requests"] == 1

    # Team isolation: Team 1 cannot read Team 2's trace.
    cross = await cp_env.client.get(f"/api/teams/{t1['id']}/traces/req_t2_secret")
    assert cross.status_code == 404
    t1_list = (await cp_env.client.get(f"/api/teams/{t1['id']}/traces")).json()
    assert t1_list["total"] == 2

    # Provider breakdown & traffic endpoints succeed.
    prov = (await cp_env.client.get(f"/api/teams/{t1['id']}/observability/providers")).json()
    assert len(prov) == 2
    traffic = (await cp_env.client.get(f"/api/teams/{t1['id']}/observability/traffic")).json()
    assert len(traffic) >= 1


@pytest.mark.asyncio
async def test_provider_analytics_grouping_nulls_isolation_and_date_filter(
    cp_env: ControlPlaneEnv,
) -> None:
    t1 = (await cp_env.client.post("/api/teams", json={"name": "Prov A", "default_provider": "openai"})).json()
    t2 = (await cp_env.client.post("/api/teams", json={"name": "Prov B", "default_provider": "gemini"})).json()
    t1_id = uuid.UUID(t1["id"])
    t2_id = uuid.UUID(t2["id"])

    # 1. Empty team returns empty list cleanly.
    empty = (await cp_env.client.get(f"/api/teams/{t1['id']}/observability/providers")).json()
    assert empty == []

    now = datetime.now(timezone.utc)
    async with cp_env.db.session_factory() as s:
        s.add_all(
            [
                # Team 1: openai/gpt-5.4-mini (2 requests: 1 success, 1 failure)
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_oa_1",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=30),
                    http_status=200,
                    status="success",
                    requested_model="auto",
                    selected_provider="openai",
                    selected_model="gpt-5.4-mini",
                    duration_ms=100.0,
                    fallback_used=False,
                    retry_count=0,
                    total_tokens=100,
                    cost_inr=Decimal("0.010000"),
                    pricing_status="configured",
                ),
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_oa_2",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=20),
                    http_status=502,
                    status="provider_error",
                    requested_model="gpt-5.4-mini",
                    selected_provider="openai",
                    selected_model="gpt-5.4-mini",
                    duration_ms=300.0,
                    fallback_used=True,
                    retry_count=2,
                    total_tokens=20,
                    cost_inr=Decimal("0.005000"),
                    pricing_status="configured",
                ),
                # Team 1: gemini/gemini-3.5-flash-lite (1 success, unconfigured pricing)
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_gm_1",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=15),
                    http_status=200,
                    status="success",
                    requested_model="auto",
                    selected_provider="gemini",
                    selected_model="gemini-3.5-flash-lite",
                    duration_ms=80.0,
                    fallback_used=True,
                    retry_count=1,
                    total_tokens=50,
                    cost_inr=None,
                    pricing_status="unconfigured",
                ),
                # Team 1: null selected_provider & null selected_model -> grouped as ("none", requested_model)
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_null_1",
                    team_id=t1_id,
                    timestamp=now - timedelta(minutes=10),
                    http_status=400,
                    status="guardrail_blocked",
                    requested_model="auto",
                    selected_provider=None,
                    selected_model=None,
                    duration_ms=10.0,
                    fallback_used=False,
                    retry_count=0,
                    total_tokens=0,
                    cost_inr=None,
                    pricing_status="unconfigured",
                ),
                # Team 1: out-of-range old record (must be excluded by date filter)
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_old_1",
                    team_id=t1_id,
                    timestamp=now - timedelta(days=3),
                    http_status=200,
                    status="success",
                    requested_model="gpt-5-nano",
                    selected_provider="openai",
                    selected_model="gpt-5-nano",
                    duration_ms=50.0,
                    total_tokens=999,
                    cost_inr=Decimal("1.000000"),
                    pricing_status="configured",
                ),
                # Team 2: must NEVER leak into Team 1 results
                RequestTrace(
                    id=uuid.uuid4(),
                    request_id="req_pa_t2_1",
                    team_id=t2_id,
                    timestamp=now - timedelta(minutes=5),
                    http_status=200,
                    status="success",
                    requested_model="gpt-5.4-mini",
                    selected_provider="openai",
                    selected_model="gpt-5.4-mini",
                    duration_ms=10.0,
                    total_tokens=5000,
                    cost_inr=Decimal("5.000000"),
                    pricing_status="configured",
                ),
            ]
        )
        await s.commit()

    start_iso = (now - timedelta(hours=2)).isoformat()
    end_iso = (now + timedelta(minutes=1)).isoformat()
    rows = (
        await cp_env.client.get(
            f"/api/teams/{t1['id']}/observability/providers",
            params={"start": start_iso, "end": end_iso},
        )
    ).json()
    assert len(rows) == 3  # old gpt-5-nano and Team 2 traces excluded
    by_key = {(r["provider"], r["model"]): r for r in rows}

    oa = by_key[("openai", "gpt-5.4-mini")]
    assert oa["total_requests"] == 2
    assert oa["successful_requests"] == 1
    assert oa["failed_requests"] == 1
    assert oa["failure_rate_percent"] == 50.0
    assert oa["avg_latency_ms"] == 200.0
    assert oa["fallback_count"] == 1
    assert oa["retry_count"] == 2
    assert oa["total_tokens"] == 120
    assert Decimal(oa["spend_inr"]) == Decimal("0.015000")
    assert oa["unconfigured_pricing_requests"] == 0

    gm = by_key[("gemini", "gemini-3.5-flash-lite")]
    assert gm["total_requests"] == 1
    assert gm["successful_requests"] == 1
    assert gm["failed_requests"] == 0
    assert gm["failure_rate_percent"] == 0.0
    assert gm["fallback_count"] == 1
    assert gm["retry_count"] == 1
    assert gm["total_tokens"] == 50
    assert gm["spend_inr"] is None
    assert gm["unconfigured_pricing_requests"] == 1

    null_row = by_key[("none", "auto")]
    assert null_row["total_requests"] == 1
    assert null_row["successful_requests"] == 0
    assert null_row["failed_requests"] == 1
    assert null_row["failure_rate_percent"] == 100.0
    assert null_row["avg_latency_ms"] == 10.0
    assert null_row["total_tokens"] == 0
    assert null_row["spend_inr"] is None

    # Team 2 sees only its own trace.
    t2_rows = (
        await cp_env.client.get(
            f"/api/teams/{t2['id']}/observability/providers",
            params={"start": start_iso, "end": end_iso},
        )
    ).json()
    assert len(t2_rows) == 1
    assert t2_rows[0]["total_tokens"] == 5000


@pytest.mark.asyncio
async def test_provider_analytics_postgresql_live() -> None:
    """Runs get_provider_analytics() against real PostgreSQL inside a rolled-back transaction."""
    import os

    pg_url = os.getenv("TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("TEST_POSTGRES_URL not set; skipping live PostgreSQL test")

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.core.models import Team
    from app.observability.service import get_provider_analytics

    engine = create_async_engine(pg_url)
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            async with AsyncSession(bind=conn, expire_on_commit=False) as s:
                now = datetime.now(timezone.utc)
                team_a = Team(id=uuid.uuid4(), name="PG Obs A", slug=f"pg-obs-a-{uuid.uuid4().hex[:6]}", status="active")
                team_b = Team(id=uuid.uuid4(), name="PG Obs B", slug=f"pg-obs-b-{uuid.uuid4().hex[:6]}", status="active")
                s.add_all([team_a, team_b])
                await s.flush()

                # Empty team
                assert await get_provider_analytics(s, team_a.id) == []

                s.add_all(
                    [
                        RequestTrace(
                            id=uuid.uuid4(),
                            request_id=f"req_pg_1_{uuid.uuid4().hex[:6]}",
                            team_id=team_a.id,
                            timestamp=now - timedelta(minutes=20),
                            http_status=200,
                            status="success",
                            requested_model="auto",
                            selected_provider="openai",
                            selected_model="gpt-5.4-mini",
                            duration_ms=120.0,
                            total_tokens=40,
                            cost_inr=Decimal("0.010000"),
                            pricing_status="configured",
                        ),
                        RequestTrace(
                            id=uuid.uuid4(),
                            request_id=f"req_pg_2_{uuid.uuid4().hex[:6]}",
                            team_id=team_a.id,
                            timestamp=now - timedelta(minutes=10),
                            http_status=400,
                            status="guardrail_blocked",
                            requested_model="auto",
                            selected_provider=None,
                            selected_model=None,
                            duration_ms=15.0,
                            total_tokens=0,
                            cost_inr=None,
                            pricing_status="unconfigured",
                        ),
                        RequestTrace(
                            id=uuid.uuid4(),
                            request_id=f"req_pg_old_{uuid.uuid4().hex[:6]}",
                            team_id=team_a.id,
                            timestamp=now - timedelta(days=5),
                            http_status=200,
                            status="success",
                            requested_model="gpt-5-nano",
                            selected_provider="openai",
                            selected_model="gpt-5-nano",
                            duration_ms=30.0,
                            total_tokens=99,
                        ),
                        RequestTrace(
                            id=uuid.uuid4(),
                            request_id=f"req_pg_b_{uuid.uuid4().hex[:6]}",
                            team_id=team_b.id,
                            timestamp=now - timedelta(minutes=5),
                            http_status=200,
                            status="success",
                            requested_model="gemini-3.5-flash-lite",
                            selected_provider="gemini",
                            selected_model="gemini-3.5-flash-lite",
                            duration_ms=80.0,
                            total_tokens=500,
                        ),
                    ]
                )
                await s.flush()

                res = await get_provider_analytics(
                    s,
                    team_a.id,
                    start=now - timedelta(hours=1),
                    end=now + timedelta(minutes=1),
                )
                assert len(res) == 2
                by_key = {(r.provider, r.model): r for r in res}
                assert by_key[("openai", "gpt-5.4-mini")].total_tokens == 40
                assert by_key[("none", "auto")].failed_requests == 1
            await tx.rollback()
    finally:
        await engine.dispose()
