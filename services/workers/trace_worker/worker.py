"""Asynchronous Redis Streams Trace Worker (M7).

Features:
- Consumer group creation (idempotent ``BUSYGROUP`` handling).
- Recovery of pending unacknowledged messages on worker restart (``XAUTOCLAIM``).
- Idempotent persistence keyed by unique ``request_id`` (zero duplicates on retry).
- Bounded retries tracked in Redis hash + dead-letter stream (``TRACE_DLQ_KEY``).
- Periodic trace retention cleanup (``TRACE_RETENTION_DAYS``).
- Heartbeat/operational metrics published to ``tomato:traces:worker_stats``.
- Graceful shutdown on ``SIGTERM`` / ``SIGINT``.
- Zero sensitive payloads logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import redis.asyncio as aioredis
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

try:
    from services.workers.trace_worker.models import RequestTrace
except ImportError:
    from models import RequestTrace  # type: ignore[no-redef]

logger = logging.getLogger("tomato.trace_worker")


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def build_trace_row(payload: dict[str, Any], *, worker_processing_ms: float) -> RequestTrace:
    """Convert a sanitized stream event dict into a ``RequestTrace`` ORM row."""
    req_id = str(payload.get("request_id") or "").strip()
    if not req_id:
        raise ValueError("Missing request_id in trace event.")
    return RequestTrace(
        id=uuid.uuid4(),
        request_id=req_id[:64],
        team_id=_parse_uuid(payload.get("team_id")),
        api_key_id=_parse_uuid(payload.get("api_key_id")),
        api_key_prefix=(str(payload["api_key_prefix"])[:20] if payload.get("api_key_prefix") else None),
        timestamp=_parse_dt(payload.get("timestamp")),
        endpoint=str(payload.get("endpoint") or "/v1/chat/completions")[:120],
        http_status=int(payload.get("http_status") or 0),
        status=str(payload.get("status") or "unknown")[:30],
        error_code=(str(payload["error_code"])[:64] if payload.get("error_code") else None),
        request_type=str(payload.get("request_type") or "chat_completion")[:30],
        is_streaming=bool(payload.get("is_streaming", False)),
        stream_error_stage=(
            str(payload["stream_error_stage"])[:30] if payload.get("stream_error_stage") else None
        ),
        duration_ms=float(payload.get("duration_ms") or 0.0),
        requested_model=str(payload.get("requested_model") or "unknown")[:120],
        selected_provider=(
            str(payload["selected_provider"])[:30] if payload.get("selected_provider") else None
        ),
        selected_model=(
            str(payload["selected_model"])[:120] if payload.get("selected_model") else None
        ),
        routing_policy=(str(payload["routing_policy"])[:50] if payload.get("routing_policy") else None),
        fallback_provider=(
            str(payload["fallback_provider"])[:30] if payload.get("fallback_provider") else None
        ),
        fallback_model=(
            str(payload["fallback_model"])[:120] if payload.get("fallback_model") else None
        ),
        fallback_used=bool(payload.get("fallback_used", False)),
        retry_count=max(0, int(payload.get("retry_count") or 0)),
        attempt_count=max(0, int(payload.get("attempt_count") or 0)),
        provider_failure_reason=(
            str(payload["provider_failure_reason"])[:240]
            if payload.get("provider_failure_reason")
            else None
        ),
        circuit_breaker_outcome=(
            str(payload["circuit_breaker_outcome"])[:40]
            if payload.get("circuit_breaker_outcome")
            else None
        ),
        input_tokens=max(0, int(payload.get("input_tokens") or 0)),
        output_tokens=max(0, int(payload.get("output_tokens") or 0)),
        total_tokens=max(0, int(payload.get("total_tokens") or 0)),
        usage_source=str(payload.get("usage_source") or "unavailable")[:20],
        cost_inr=_parse_decimal(payload.get("cost_inr")),
        pricing_status=str(payload.get("pricing_status") or "unconfigured")[:30],
        cache_outcome=str(payload.get("cache_outcome") or "bypass")[:20],
        cache_lookup_ms=(
            float(payload["cache_lookup_ms"]) if payload.get("cache_lookup_ms") is not None else None
        ),
        cache_similarity=(
            float(payload["cache_similarity"]) if payload.get("cache_similarity") is not None else None
        ),
        cache_savings_estimate_inr=_parse_decimal(payload.get("cache_savings_estimate_inr")),
        pii_detected=bool(payload.get("pii_detected", False)),
        pii_categories=list(payload.get("pii_categories") or []),
        blocked_topic_outcome=(
            str(payload["blocked_topic_outcome"])[:40] if payload.get("blocked_topic_outcome") else None
        ),
        prompt_injection_outcome=(
            str(payload["prompt_injection_outcome"])[:40]
            if payload.get("prompt_injection_outcome")
            else None
        ),
        output_redaction_outcome=(
            str(payload["output_redaction_outcome"])[:40]
            if payload.get("output_redaction_outcome")
            else None
        ),
        json_schema_outcome=(
            str(payload["json_schema_outcome"])[:40] if payload.get("json_schema_outcome") else None
        ),
        repair_retry_outcome=(
            str(payload["repair_retry_outcome"])[:40] if payload.get("repair_retry_outcome") else None
        ),
        prompt_id=_parse_uuid(payload.get("prompt_id")),
        prompt_version=(
            int(payload["prompt_version"]) if payload.get("prompt_version") is not None else None
        ),
        eval_run_id=_parse_uuid(payload.get("eval_run_id")),
        eval_combination_id=_parse_uuid(payload.get("eval_combination_id")),
        gateway_overhead_ms=(
            float(payload["gateway_overhead_ms"])
            if payload.get("gateway_overhead_ms") is not None
            else None
        ),
        provider_duration_ms=(
            float(payload["provider_duration_ms"])
            if payload.get("provider_duration_ms") is not None
            else None
        ),
        queue_enqueue_ms=(
            float(payload["queue_enqueue_ms"])
            if payload.get("queue_enqueue_ms") is not None
            else None
        ),
        worker_processing_ms=round(worker_processing_ms, 3),
    )


class TraceWorker:
    """Consumes trace events from a Redis Stream and persists them idempotently."""

    def __init__(
        self,
        redis_client: Any,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        stream_key: str = "tomato:traces",
        dlq_key: str = "tomato:traces:dlq",
        retry_hash_key: str = "tomato:traces:retries",
        stats_hash_key: str = "tomato:traces:worker_stats",
        consumer_group: str = "tomato-trace-workers",
        consumer_name: str | None = None,
        batch_size: int = 50,
        block_ms: int = 1000,
        max_retries: int = 3,
        claim_idle_ms: int = 30000,
        retention_days: int = 30,
        dlq_maxlen: int = 10000,
        heartbeat_file: str | None = None,
    ) -> None:
        self.redis = redis_client
        self.session_factory = session_factory
        self.stream_key = stream_key
        self.dlq_key = dlq_key
        self.retry_hash_key = retry_hash_key
        self.stats_hash_key = stats_hash_key
        self.consumer_group = consumer_group
        self.consumer_name = consumer_name or f"{socket.gethostname()}-{os.getpid()}"
        self.batch_size = max(1, int(batch_size))
        self.block_ms = max(50, int(block_ms))
        self.max_retries = max(1, int(max_retries))
        self.claim_idle_ms = max(1000, int(claim_idle_ms))
        self.retention_days = max(1, int(retention_days))
        self.dlq_maxlen = max(100, int(dlq_maxlen))
        self.heartbeat_file = heartbeat_file
        self._stop = asyncio.Event()

        self.processed_count = 0
        self.duplicate_count = 0
        self.failed_count = 0
        self.dlq_count = 0
        self.retried_count = 0

    def request_stop(self) -> None:
        self._stop.set()

    async def ensure_group(self) -> None:
        """Create the consumer group idempotently."""
        try:
            await self.redis.xgroup_create(
                self.stream_key,
                self.consumer_group,
                id="0",
                mkstream=True,
            )
            logger.info("Created consumer group=%s stream=%s", self.consumer_group, self.stream_key)
        except Exception as exc:
            if "BUSYGROUP" in str(exc):
                return
            raise

    async def _persist_idempotently(self, payload: dict[str, Any], started: float) -> str:
        """Insert a trace row, returning 'inserted' or 'duplicate'."""
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        row = build_trace_row(payload, worker_processing_ms=elapsed_ms)
        async with self.session_factory() as session:
            session.add(row)
            try:
                await session.commit()
                return "inserted"
            except IntegrityError:
                await session.rollback()
                return "duplicate"

    async def _move_to_dlq(self, msg_id: str, fields: dict[str, Any], reason: str, attempts: int) -> None:
        await self.redis.xadd(
            self.dlq_key,
            {
                "original_id": msg_id,
                "reason": reason[:200],
                "attempts": str(attempts),
                "failed_at": datetime.now(timezone.utc).isoformat(),
                "event": str(fields.get("event") or ""),
            },
            maxlen=self.dlq_maxlen,
            approximate=True,
        )
        await self.redis.hdel(self.retry_hash_key, msg_id)
        await self.redis.xack(self.stream_key, self.consumer_group, msg_id)
        self.dlq_count += 1

    async def process_message(self, msg_id: str, fields: dict[str, Any]) -> str:
        """Process one stream entry with idempotency, bounded retries, and DLQ handling.

        Returns one of: ``inserted``, ``duplicate``, ``retry``, ``dlq``.
        """
        started = time.perf_counter()
        raw_event = fields.get("event")
        try:
            if not raw_event:
                raise ValueError("Empty event payload")
            payload = json.loads(raw_event) if isinstance(raw_event, str) else dict(raw_event)
            if not isinstance(payload, dict):
                raise ValueError("Trace event must be a JSON object")

            outcome = await self._persist_idempotently(payload, started)
            await self.redis.hdel(self.retry_hash_key, msg_id)
            await self.redis.xack(self.stream_key, self.consumer_group, msg_id)
            if outcome == "duplicate":
                self.duplicate_count += 1
            else:
                self.processed_count += 1
            return outcome
        except Exception as exc:
            err_type = type(exc).__name__
            self.failed_count += 1
            attempts = int(await self.redis.hincrby(self.retry_hash_key, msg_id, 1))
            if attempts >= self.max_retries:
                logger.warning(
                    "Trace event moved to DLQ msg_id=%s attempts=%d err=%s",
                    msg_id,
                    attempts,
                    err_type,
                )
                await self._move_to_dlq(msg_id, fields, err_type, attempts)
                return "dlq"
            self.retried_count += 1
            logger.warning(
                "Trace event will retry msg_id=%s attempt=%d/%d err=%s",
                msg_id,
                attempts,
                self.max_retries,
                err_type,
            )
            return "retry"

    async def reclaim_stale_pending(self, *, min_idle_ms: int | None = None) -> int:
        """Recover unacknowledged messages left behind by crashed/restarted workers."""
        idle = self.claim_idle_ms if min_idle_ms is None else min_idle_ms
        try:
            res = await self.redis.xautoclaim(
                self.stream_key,
                self.consumer_group,
                self.consumer_name,
                min_idle_time=idle,
                start_id="0-0",
                count=self.batch_size,
            )
            messages = res[1] if isinstance(res, (list, tuple)) and len(res) >= 2 else []
        except Exception as exc:
            logger.debug("xautoclaim unavailable err=%s", type(exc).__name__)
            return 0

        handled = 0
        for msg_id, fields in messages:
            await self.process_message(str(msg_id), dict(fields))
            handled += 1
        return handled

    async def process_once(self) -> int:
        """Read and process up to ``batch_size`` new messages."""
        resp = await self.redis.xreadgroup(
            groupname=self.consumer_group,
            consumername=self.consumer_name,
            streams={self.stream_key: ">"},
            count=self.batch_size,
            block=self.block_ms,
        )
        if not resp:
            return 0
        count = 0
        for _stream, entries in resp:
            for msg_id, fields in entries:
                await self.process_message(str(msg_id), dict(fields))
                count += 1
        return count

    async def run_retention_cleanup(self) -> int:
        """Delete traces older than ``retention_days``."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.retention_days)
        async with self.session_factory() as session:
            result = await session.execute(
                delete(RequestTrace).where(RequestTrace.timestamp < cutoff)
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def publish_heartbeat(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await self.redis.hset(
                self.stats_hash_key,
                mapping={
                    "consumer_name": self.consumer_name,
                    "last_heartbeat": now_iso,
                    "processed_count": str(self.processed_count),
                    "duplicate_count": str(self.duplicate_count),
                    "failed_count": str(self.failed_count),
                    "retried_count": str(self.retried_count),
                    "dlq_count": str(self.dlq_count),
                },
            )
        except Exception:
            pass
        if self.heartbeat_file:
            try:
                Path(self.heartbeat_file).write_text(now_iso, encoding="utf-8")
            except OSError:
                pass

    async def run_forever(self) -> None:
        await self.ensure_group()
        await self.reclaim_stale_pending(min_idle_ms=0)
        last_reclaim = time.monotonic()
        last_cleanup = time.monotonic()
        logger.info("Trace worker started consumer=%s stream=%s", self.consumer_name, self.stream_key)
        while not self._stop.is_set():
            try:
                await self.process_once()
                now = time.monotonic()
                if now - last_reclaim >= 15.0:
                    await self.reclaim_stale_pending()
                    last_reclaim = now
                if now - last_cleanup >= 3600.0:
                    deleted = await self.run_retention_cleanup()
                    if deleted:
                        logger.info("Retention cleanup removed %d old trace(s).", deleted)
                    last_cleanup = now
                await self.publish_heartbeat()
            except Exception as exc:
                logger.warning("Trace worker loop error=%s", type(exc).__name__)
                await asyncio.sleep(1.0)
        await self.publish_heartbeat()
        logger.info("Trace worker stopped cleanly consumer=%s", self.consumer_name)


async def _main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    database_url = os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://tomato:tomato_dev_password@postgres:5432/tomato_ai",
    ).strip()
    if database_url.startswith("postgres://"):
        database_url = "postgresql+asyncpg://" + database_url[len("postgres://") :]
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+asyncpg://" + database_url[len("postgresql://") :]
    if database_url.startswith("postgresql+asyncpg://") and "sslmode=" in database_url:
        parts = urlsplit(database_url)
        query = [(k if k != "sslmode" else "ssl", v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        database_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    engine = create_async_engine(database_url, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis_client = aioredis.from_url(redis_url, encoding="utf-8", decode_responses=True)

    worker = TraceWorker(
        redis_client,
        session_factory,
        stream_key=os.getenv("TRACE_STREAM_KEY", "tomato:traces"),
        dlq_key=os.getenv("TRACE_DLQ_KEY", "tomato:traces:dlq"),
        consumer_group=os.getenv("TRACE_CONSUMER_GROUP", "tomato-trace-workers"),
        batch_size=int(os.getenv("TRACE_BATCH_SIZE", "50")),
        block_ms=int(os.getenv("TRACE_BLOCK_MS", "1000")),
        max_retries=int(os.getenv("TRACE_MAX_RETRIES", "3")),
        claim_idle_ms=int(os.getenv("TRACE_CLAIM_IDLE_MS", "30000")),
        retention_days=int(os.getenv("TRACE_RETENTION_DAYS", "30")),
        heartbeat_file=os.getenv("TRACE_HEARTBEAT_FILE", "/tmp/trace_worker_heartbeat"),
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, worker.request_stop)
        except NotImplementedError:
            pass

    try:
        await worker.run_forever()
    finally:
        await redis_client.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
