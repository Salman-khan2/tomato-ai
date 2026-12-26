"""PostgreSQL + pgvector semantic cache store, metrics tracking, and invalidation (M4).

On PostgreSQL, similarity search executes native pgvector cosine distance (``<=>``)
backed by the HNSW index created in ``0003_m4_semantic_cache``.
On SQLite (unit/integration tests), exact Python cosine similarity runs against the
same strict team, embedding model, dimension, fingerprint, and TTL filters.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cache.embeddings import cosine_similarity
from app.core.models import CacheMetrics, SemanticCacheEntry

logger = logging.getLogger(__name__)


def _utc_now(now: datetime | None = None) -> datetime:
    ts = now or datetime.now(timezone.utc)
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _format_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def build_cache_key(
    *,
    team_id: uuid.UUID,
    request_fingerprint: str,
    embedding_model: str,
    embedding_dim: int,
    embedding: list[float],
) -> str:
    vec_hash = hashlib.sha256(
        ",".join(f"{x:.6f}" for x in embedding[:64]).encode("utf-8")
    ).hexdigest()[:16]
    raw = f"{team_id}:{request_fingerprint}:{embedding_model}:{embedding_dim}:{vec_hash}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CacheLookupHit:
    entry_id: uuid.UUID
    similarity: float
    cached_response: dict[str, Any]
    model: str
    cache_metadata: dict[str, Any]
    estimated_savings_inr: Decimal


class SemanticCacheStore:
    """Team-isolated semantic cache backed by PostgreSQL + pgvector."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        default_ttl_seconds: int = 3600,
        default_top_k: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self.default_ttl_seconds = max(1, default_ttl_seconds)
        self.default_top_k = max(1, min(default_top_k, 20))

    async def lookup(
        self,
        *,
        team_id: uuid.UUID,
        embedding: list[float],
        embedding_model: str,
        embedding_dim: int,
        request_fingerprint: str,
        similarity_threshold: float,
        top_k: int | None = None,
        now: datetime | None = None,
    ) -> CacheLookupHit | None:
        """Find the best compatible, unexpired cached entry strictly inside ``team_id``."""
        ts = _utc_now(now)
        k = max(1, min(top_k or self.default_top_k, 20))
        bound = self._session_factory.kw.get("bind")
        is_postgres = bound is not None and bound.dialect.name == "postgresql"

        async with self._session_factory() as session:
            best_entry: SemanticCacheEntry | None = None
            best_similarity = 0.0

            if is_postgres:
                query = text(
                    """
                    SELECT id, 1 - (embedding <=> CAST(:qvec AS vector)) AS similarity
                    FROM semantic_cache_entries
                    WHERE team_id = :team_id
                      AND embedding_model = :emb_model
                      AND embedding_dim = :emb_dim
                      AND request_fingerprint = :fp
                      AND expires_at > :now
                    ORDER BY embedding <=> CAST(:qvec AS vector) ASC
                    LIMIT :top_k
                    """
                )
                rows = (
                    await session.execute(
                        query,
                        {
                            "qvec": _format_pgvector(embedding),
                            "team_id": str(team_id),
                            "emb_model": embedding_model,
                            "emb_dim": embedding_dim,
                            "fp": request_fingerprint,
                            "now": ts,
                            "top_k": k,
                        },
                    )
                ).all()
                if rows and float(rows[0][1]) >= similarity_threshold:
                    best_similarity = float(rows[0][1])
                    best_entry = (
                        await session.execute(
                            select(SemanticCacheEntry).where(
                                SemanticCacheEntry.id == uuid.UUID(str(rows[0][0])),
                                SemanticCacheEntry.team_id == team_id,
                            )
                        )
                    ).scalar_one_or_none()
            else:
                stmt = select(SemanticCacheEntry).where(
                    SemanticCacheEntry.team_id == team_id,
                    SemanticCacheEntry.embedding_model == embedding_model,
                    SemanticCacheEntry.embedding_dim == embedding_dim,
                    SemanticCacheEntry.request_fingerprint == request_fingerprint,
                    SemanticCacheEntry.expires_at > ts,
                )
                candidates = (await session.execute(stmt)).scalars().all()
                scored = sorted(
                    (
                        (cosine_similarity(embedding, entry.embedding), entry)
                        for entry in candidates
                    ),
                    key=lambda pair: pair[0],
                    reverse=True,
                )[:k]
                if scored and scored[0][0] >= similarity_threshold:
                    best_similarity, best_entry = scored[0]

            if best_entry is None:
                return None

            # Defensive expiry guard even after selection.
            exp = best_entry.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= ts:
                return None

            await session.execute(
                update(SemanticCacheEntry)
                .where(SemanticCacheEntry.id == best_entry.id)
                .values(hit_count=SemanticCacheEntry.hit_count + 1)
            )
            await session.commit()

            raw_savings = (best_entry.cache_metadata or {}).get("estimated_cost_inr", "0")
            try:
                est_savings = Decimal(str(raw_savings))
            except Exception:
                est_savings = Decimal("0.000000")

            return CacheLookupHit(
                entry_id=best_entry.id,
                similarity=round(best_similarity, 6),
                cached_response=dict(best_entry.cached_response),
                model=best_entry.model,
                cache_metadata=dict(best_entry.cache_metadata or {}),
                estimated_savings_inr=est_savings,
            )

    async def store(
        self,
        *,
        team_id: uuid.UUID,
        embedding: list[float],
        embedding_model: str,
        embedding_dim: int,
        request_fingerprint: str,
        model: str,
        generation_config: dict[str, Any],
        cached_response: dict[str, Any],
        cache_metadata: dict[str, Any],
        prompt_version: str | None = None,
        ttl_seconds: int | None = None,
        now: datetime | None = None,
    ) -> uuid.UUID:
        """Persist a safe, eligible cached response (never stores raw user prompt text)."""
        ts = _utc_now(now)
        ttl = max(1, ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds)
        expires_at = ts + timedelta(seconds=ttl)
        cache_key = build_cache_key(
            team_id=team_id,
            request_fingerprint=request_fingerprint,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            embedding=embedding,
        )

        entry = SemanticCacheEntry(
            id=uuid.uuid4(),
            team_id=team_id,
            cache_key=cache_key,
            embedding=embedding,
            embedding_model=embedding_model,
            embedding_dim=embedding_dim,
            request_fingerprint=request_fingerprint,
            model=model,
            generation_config=generation_config,
            prompt_version=prompt_version,
            cached_response=cached_response,
            cache_metadata=cache_metadata,
            hit_count=0,
            expires_at=expires_at,
        )

        async with self._session_factory() as session:
            session.add(entry)
            try:
                await session.commit()
                return entry.id
            except IntegrityError:
                await session.rollback()
                # Concurrent insert for the same cache_key: refresh response and TTL idempotently.
                existing = (
                    await session.execute(
                        select(SemanticCacheEntry).where(
                            SemanticCacheEntry.cache_key == cache_key,
                            SemanticCacheEntry.team_id == team_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    existing.cached_response = cached_response
                    existing.cache_metadata = cache_metadata
                    existing.expires_at = expires_at
                    await session.commit()
                    return existing.id
                raise

    async def delete_expired(self, *, now: datetime | None = None) -> int:
        ts = _utc_now(now)
        async with self._session_factory() as session:
            result = await session.execute(
                delete(SemanticCacheEntry).where(SemanticCacheEntry.expires_at <= ts)
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def invalidate_team(self, team_id: uuid.UUID) -> int:
        async with self._session_factory() as session:
            result = await session.execute(
                delete(SemanticCacheEntry).where(SemanticCacheEntry.team_id == team_id)
            )
            await session.commit()
            return int(result.rowcount or 0)

    async def invalidate_entry(self, team_id: uuid.UUID, entry_id: uuid.UUID) -> bool:
        async with self._session_factory() as session:
            result = await session.execute(
                delete(SemanticCacheEntry).where(
                    SemanticCacheEntry.id == entry_id,
                    SemanticCacheEntry.team_id == team_id,
                )
            )
            await session.commit()
            return (result.rowcount or 0) > 0

    async def record_metrics(
        self,
        *,
        team_id: uuid.UUID,
        hit: bool = False,
        miss: bool = False,
        error: bool = False,
        embedding_latency_ms: float = 0.0,
        search_latency_ms: float = 0.0,
        store_latency_ms: float = 0.0,
        stored: bool = False,
        estimated_savings_inr: Decimal = Decimal("0.000000"),
        now: datetime | None = None,
    ) -> None:
        """Persist per-team cache metrics separately from confirmed billing usage_records."""
        ts = _utc_now(now)
        day = ts.strftime("%Y-%m-%d")
        lookup_inc = 1 if (hit or miss) else 0
        hit_inc = 1 if hit else 0
        miss_inc = 1 if miss else 0
        err_inc = 1 if error else 0
        store_inc = 1 if stored else 0

        try:
            async with self._session_factory() as session:
                row = (
                    await session.execute(
                        select(CacheMetrics).where(
                            CacheMetrics.team_id == team_id,
                            CacheMetrics.period_day == day,
                        )
                    )
                ).scalar_one_or_none()

                if row is None:
                    row = CacheMetrics(
                        id=uuid.uuid4(),
                        team_id=team_id,
                        period_day=day,
                        lookups=lookup_inc,
                        hits=hit_inc,
                        misses=miss_inc,
                        errors=err_inc,
                        embedding_latency_ms_sum=embedding_latency_ms,
                        search_latency_ms_sum=search_latency_ms,
                        store_latency_ms_sum=store_latency_ms,
                        store_count=store_inc,
                        estimated_calls_avoided=hit_inc,
                        estimated_savings_inr=estimated_savings_inr if hit else Decimal("0.000000"),
                    )
                    session.add(row)
                    try:
                        await session.commit()
                        return
                    except IntegrityError:
                        await session.rollback()

                await session.execute(
                    update(CacheMetrics)
                    .where(CacheMetrics.team_id == team_id, CacheMetrics.period_day == day)
                    .values(
                        lookups=CacheMetrics.lookups + lookup_inc,
                        hits=CacheMetrics.hits + hit_inc,
                        misses=CacheMetrics.misses + miss_inc,
                        errors=CacheMetrics.errors + err_inc,
                        embedding_latency_ms_sum=CacheMetrics.embedding_latency_ms_sum + embedding_latency_ms,
                        search_latency_ms_sum=CacheMetrics.search_latency_ms_sum + search_latency_ms,
                        store_latency_ms_sum=CacheMetrics.store_latency_ms_sum + store_latency_ms,
                        store_count=CacheMetrics.store_count + store_inc,
                        estimated_calls_avoided=CacheMetrics.estimated_calls_avoided + hit_inc,
                        estimated_savings_inr=CacheMetrics.estimated_savings_inr
                        + (estimated_savings_inr if hit else Decimal("0.000000")),
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.warning("Failed to persist cache metrics team=%s error=%s", team_id, type(exc).__name__)
