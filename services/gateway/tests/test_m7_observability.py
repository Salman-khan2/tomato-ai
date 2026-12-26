"""Unit, privacy, failure-mode, and 50-concurrent-request load tests for M7 Gateway tracing."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import update

from app.core.models import TeamPolicy
from app.observability.tracer import TraceEvent, TraceProducer
from tests.conftest import GatewayTestEnv, seed_team_and_key


class FakeRedisStream:
    """In-memory Redis Streams double capturing XADD entries without network access."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.entries: list[tuple[str, dict[str, str]]] = []
        self._seq = 0

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        if self.fail:
            raise ConnectionError("Simulated Redis outage")
        self._seq += 1
        msg_id = f"{self._seq}-0"
        self.entries.append((msg_id, dict(fields)))
        if maxlen and len(self.entries) > maxlen:
            self.entries = self.entries[-maxlen:]
        return msg_id

    async def xlen(self, stream: str) -> int:
        if self.fail:
            raise ConnectionError("Simulated Redis outage")
        return len(self.entries)

    def decoded_events(self) -> list[dict[str, Any]]:
        return [json.loads(fields["event"]) for _, fields in self.entries]


def _attach_stream(env: GatewayTestEnv, stream: FakeRedisStream, *, mode: str = "best_effort") -> TraceProducer:
    producer = TraceProducer(stream, enabled=True, stream_key="tomato:traces", redis_mode=mode)
    env.client._transport.app.state.tracer = producer  # type: ignore[attr-defined]
    return producer


@pytest.mark.asyncio
async def test_gateway_emits_sanitized_trace_without_pii_or_secrets(gateway_env: GatewayTestEnv) -> None:
    stream = FakeRedisStream()
    _attach_stream(gateway_env, stream)

    raw_key = "tmt_m7secret_superprivatekey12345"
    async with gateway_env.db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="m7-privacy", raw_key=raw_key)
        await session.execute(
            update(TeamPolicy)
            .where(TeamPolicy.team_id == team.id)
            .values(blocked_topics=["classified merger"])
        )
        await session.commit()

    eval_run_id = str(uuid.uuid4())
    eval_combo_id = str(uuid.uuid4())
    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {raw_key}",
            "X-Tomato-Eval-Run-Id": eval_run_id,
            "X-Tomato-Eval-Combo-Id": eval_combo_id,
        },
        json={
            "model": "gpt-5.4-mini",
            "messages": [
                {"role": "user", "content": "Email alice.secret@example.com or call +91 9876543210"}
            ],
        },
    )
    assert resp.status_code == 200
    events = stream.decoded_events()
    assert len(events) == 1
    ev = events[0]
    raw_json = json.dumps(ev)

    # Privacy assertions: NEVER leak API keys, raw prompts, responses, or PII values.
    assert raw_key not in raw_json
    assert "alice.secret@example.com" not in raw_json
    assert "9876543210" not in raw_json
    assert "Hello from openai" not in raw_json
    assert ev["pii_detected"] is True
    assert "EMAIL" in ev["pii_categories"]
    assert "PHONE_IN" in ev["pii_categories"]
    assert ev["eval_run_id"] == eval_run_id
    assert ev["eval_combination_id"] == eval_combo_id
    assert ev["request_type"] == "eval"
    assert ev["request_id"] == resp.headers["X-Tomato-Request-Id"]


@pytest.mark.asyncio
async def test_streaming_and_guardrail_block_emit_traces(gateway_env: GatewayTestEnv) -> None:
    stream = FakeRedisStream()
    _attach_stream(gateway_env, stream)

    async with gateway_env.db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="m7-stream", raw_key="tm_m7_stream_key")
        await session.execute(
            update(TeamPolicy)
            .where(TeamPolicy.team_id == team.id)
            .values(blocked_topics=["crypto scam"])
        )
        await session.commit()

    # 1. Streaming completion emits trace after stream completes.
    async with gateway_env.client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": "Bearer tm_m7_stream_key"},
        json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Hi"}], "stream": True},
    ) as resp:
        assert resp.status_code == 200
        async for _ in resp.aiter_text():
            pass

    # 2. Guardrail-blocked request emits trace with blocked_topic_outcome="blocked".
    blocked = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer tm_m7_stream_key"},
        json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Help with crypto scam"}]},
    )
    assert blocked.status_code == 400

    events = stream.decoded_events()
    assert len(events) == 2
    assert events[0]["is_streaming"] is True
    assert events[0]["status"] == "success"
    assert events[1]["status"] == "guardrail_blocked"
    assert events[1]["blocked_topic_outcome"] == "blocked"


@pytest.mark.asyncio
async def test_redis_unavailable_best_effort_vs_strict_mode(gateway_env: GatewayTestEnv) -> None:
    stream = FakeRedisStream(fail=True)
    producer = _attach_stream(gateway_env, stream, mode="best_effort")

    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="m7-redis-down", raw_key="tm_m7_redis_down")

    # Best-effort preserves availability and records dropped_count.
    ok = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer tm_m7_redis_down"},
        json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert ok.status_code == 200
    assert producer.stats.dropped_count == 1
    assert producer.stats.error_count == 1

    health = await gateway_env.client.get("/health/observability")
    assert health.status_code == 200
    assert health.json()["producer"]["dropped_count"] == 1

    # Strict mode returns 503 trace_pipeline_unavailable when Redis enqueue fails.
    _attach_stream(gateway_env, stream, mode="strict")
    strict = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer tm_m7_redis_down"},
        json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert strict.status_code == 503
    assert strict.json()["error"]["code"] == "trace_pipeline_unavailable"


@pytest.mark.asyncio
async def test_50_concurrent_requests_trace_overhead_load(gateway_env: GatewayTestEnv) -> None:
    stream = FakeRedisStream()
    producer = _attach_stream(gateway_env, stream)

    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="m7-load", raw_key="tm_m7_load_key")

    async def _one() -> int:
        r = await gateway_env.client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer tm_m7_load_key"},
            json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Ping"}]},
        )
        return r.status_code

    started = time.perf_counter()
    statuses = await asyncio.gather(*[_one() for _ in range(50)])
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert statuses.count(200) == 50
    assert len(stream.entries) == 50
    snap = producer.stats.snapshot()
    assert snap["enqueued_count"] == 50
    assert snap["dropped_count"] == 0
    assert snap["avg_enqueue_ms"] is not None
    print(
        f"\n[M7 Load Test] 50 concurrent reqs completed in {elapsed_ms:.1f}ms; "
        f"avg_enqueue_ms={snap['avg_enqueue_ms']}ms; dropped={snap['dropped_count']}"
    )


def test_trace_event_sanitizes_failure_reason_and_categories() -> None:
    ev = TraceEvent(
        request_id="req_test1",
        timestamp="2026-12-22T05:00:00+00:00",
        endpoint="/v1/chat/completions",
        http_status=502,
        status="provider_error",
        requested_model="gpt-5.4-mini",
        provider_failure_reason="Auth failed Bearer secret-token-12345 sk-abcdefghijklmnop",
        pii_categories=["email", "phone_in", "alice@example.com"],
    )
    sanitized = ev.to_sanitized_dict()
    assert "secret-token-12345" not in sanitized["provider_failure_reason"]
    assert "sk-abcdefghijklmnop" not in sanitized["provider_failure_reason"]
    # Raw email address cannot sneak into pii_categories.
    assert sanitized["pii_categories"] == ["EMAIL", "PHONE_IN"]
