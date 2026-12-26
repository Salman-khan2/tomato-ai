"""Business logic for semantic cache config, metrics, entries, and invalidation (M4)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cache.schemas import (
    CacheConfigUpdateRequest,
    CacheEntryMetadata,
    TeamCacheSummary,
)
from app.core.models import CacheMetrics, SemanticCacheEntry, Team, TeamPolicy
from app.teams.service import TeamNotFoundError


class CacheEntryNotFoundError(Exception):
    """Raised when a cache entry does not exist for the requested team."""


async def _build_summary(session: AsyncSession, team: Team) -> TeamCacheSummary:
    now = datetime.now(timezone.utc)
    policy = team.policy
    cache_enabled = bool(policy.cache_enabled) if policy else True
    threshold = float(policy.cache_similarity_threshold) if policy else 0.92
    ttl = policy.cache_ttl_seconds if policy else None

    active_entries = int(
        (
            await session.execute(
                select(func.count(SemanticCacheEntry.id)).where(
                    SemanticCacheEntry.team_id == team.id,
                    SemanticCacheEntry.expires_at > now,
                )
            )
        ).scalar_one()
    )

    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(CacheMetrics.lookups), 0),
                func.coalesce(func.sum(CacheMetrics.hits), 0),
                func.coalesce(func.sum(CacheMetrics.misses), 0),
                func.coalesce(func.sum(CacheMetrics.errors), 0),
                func.coalesce(func.sum(CacheMetrics.embedding_latency_ms_sum), 0.0),
                func.coalesce(func.sum(CacheMetrics.search_latency_ms_sum), 0.0),
                func.coalesce(func.sum(CacheMetrics.store_latency_ms_sum), 0.0),
                func.coalesce(func.sum(CacheMetrics.store_count), 0),
                func.coalesce(func.sum(CacheMetrics.estimated_calls_avoided), 0),
                func.coalesce(func.sum(CacheMetrics.estimated_savings_inr), Decimal("0")),
            ).where(CacheMetrics.team_id == team.id)
        )
    ).one()

    lookups = int(row[0])
    hits = int(row[1])
    misses = int(row[2])
    errors = int(row[3])
    emb_sum = float(row[4])
    search_sum = float(row[5])
    store_sum = float(row[6])
    store_count = int(row[7])
    calls_avoided = int(row[8])
    est_savings = Decimal(str(row[9]))

    hit_rate = round((hits / lookups) * 100.0, 2) if lookups > 0 else 0.0

    return TeamCacheSummary(
        team_id=team.id,
        team_name=team.name,
        team_slug=team.slug,
        cache_enabled=cache_enabled,
        cache_similarity_threshold=threshold,
        cache_ttl_seconds=ttl,
        active_entries=active_entries,
        total_lookups=lookups,
        total_hits=hits,
        total_misses=misses,
        total_errors=errors,
        hit_rate_percent=hit_rate,
        avg_embedding_latency_ms=round(emb_sum / lookups, 2) if lookups > 0 else None,
        avg_search_latency_ms=round(search_sum / lookups, 2) if lookups > 0 else None,
        avg_store_latency_ms=round(store_sum / store_count, 2) if store_count > 0 else None,
        estimated_calls_avoided=calls_avoided,
        estimated_savings_inr=est_savings,
    )


async def list_cache_summaries(session: AsyncSession) -> list[TeamCacheSummary]:
    teams = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).order_by(Team.created_at.desc())
        )
    ).scalars().all()
    return [await _build_summary(session, team) for team in teams]


async def get_team_cache_config(session: AsyncSession, team_id: uuid.UUID) -> TeamCacheSummary:
    team = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).where(Team.id == team_id)
        )
    ).scalar_one_or_none()
    if team is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")
    return await _build_summary(session, team)


async def update_team_cache_config(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: CacheConfigUpdateRequest,
) -> TeamCacheSummary:
    policy = (
        await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team_id))
    ).scalar_one_or_none()
    if policy is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    fields_set = payload.model_fields_set
    if "cache_enabled" in fields_set and payload.cache_enabled is not None:
        policy.cache_enabled = payload.cache_enabled
    if "cache_similarity_threshold" in fields_set and payload.cache_similarity_threshold is not None:
        policy.cache_similarity_threshold = payload.cache_similarity_threshold
    if "cache_ttl_seconds" in fields_set:
        policy.cache_ttl_seconds = payload.cache_ttl_seconds

    await session.commit()
    return await get_team_cache_config(session, team_id)


async def list_team_cache_entries(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    limit: int = 50,
) -> list[CacheEntryMetadata]:
    team_exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
    if team_exists is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    stmt = (
        select(SemanticCacheEntry)
        .where(SemanticCacheEntry.team_id == team_id)
        .order_by(SemanticCacheEntry.created_at.desc())
        .limit(min(max(1, limit), 200))
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        CacheEntryMetadata(
            id=row.id,
            team_id=row.team_id,
            model=row.model,
            embedding_model=row.embedding_model,
            embedding_dim=row.embedding_dim,
            prompt_version=row.prompt_version,
            hit_count=row.hit_count,
            cache_metadata=dict(row.cache_metadata or {}),
            created_at=row.created_at,
            expires_at=row.expires_at,
        )
        for row in rows
    ]


async def invalidate_team_cache(session: AsyncSession, team_id: uuid.UUID) -> int:
    team_exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
    if team_exists is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    result = await session.execute(
        delete(SemanticCacheEntry).where(SemanticCacheEntry.team_id == team_id)
    )
    await session.commit()
    return int(result.rowcount or 0)


async def invalidate_cache_entry(
    session: AsyncSession,
    team_id: uuid.UUID,
    entry_id: uuid.UUID,
) -> None:
    result = await session.execute(
        delete(SemanticCacheEntry).where(
            SemanticCacheEntry.id == entry_id,
            SemanticCacheEntry.team_id == team_id,
        )
    )
    await session.commit()
    if (result.rowcount or 0) == 0:
        raise CacheEntryNotFoundError(f"Cache entry '{entry_id}' not found for team '{team_id}'.")


async def cleanup_expired_entries(session: AsyncSession) -> int:
    now = datetime.now(timezone.utc)
    result = await session.execute(
        delete(SemanticCacheEntry).where(SemanticCacheEntry.expires_at <= now)
    )
    await session.commit()
    return int(result.rowcount or 0)
