"""HTTP routes for semantic cache configuration, metrics, and invalidation (M4)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.schemas import (
    CacheConfigUpdateRequest,
    CacheEntryMetadata,
    CacheInvalidationResponse,
    TeamCacheSummary,
)
from app.cache.service import (
    CacheEntryNotFoundError,
    cleanup_expired_entries,
    get_team_cache_config,
    invalidate_cache_entry,
    invalidate_team_cache,
    list_cache_summaries,
    list_team_cache_entries,
    update_team_cache_config,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(tags=["Semantic Cache"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.get("/api/teams/cache/summary", response_model=list[TeamCacheSummary])
async def list_cache_summaries_endpoint(
    session: AsyncSession = Depends(get_db_session),
) -> list[TeamCacheSummary]:
    """Return semantic cache configuration and metrics across all teams."""
    return await list_cache_summaries(session)


@router.get("/api/teams/{team_id}/cache/config", response_model=TeamCacheSummary)
async def get_cache_config_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> TeamCacheSummary:
    try:
        return await get_team_cache_config(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/api/teams/{team_id}/cache/config", response_model=TeamCacheSummary)
async def update_cache_config_endpoint(
    team_id: uuid.UUID,
    payload: CacheConfigUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamCacheSummary:
    try:
        return await update_team_cache_config(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/cache/entries", response_model=list[CacheEntryMetadata])
async def list_cache_entries_endpoint(
    team_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
) -> list[CacheEntryMetadata]:
    try:
        return await list_team_cache_entries(session, team_id, limit=limit)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/api/teams/{team_id}/cache", response_model=CacheInvalidationResponse)
async def invalidate_team_cache_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> CacheInvalidationResponse:
    try:
        deleted = await invalidate_team_cache(session, team_id)
        return CacheInvalidationResponse(deleted_count=deleted)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete(
    "/api/teams/{team_id}/cache/{entry_id}",
    response_model=CacheInvalidationResponse,
)
async def invalidate_cache_entry_endpoint(
    team_id: uuid.UUID,
    entry_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> CacheInvalidationResponse:
    try:
        await invalidate_cache_entry(session, team_id, entry_id)
        return CacheInvalidationResponse(deleted_count=1)
    except CacheEntryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/cache/cleanup", response_model=CacheInvalidationResponse)
async def cleanup_expired_cache_endpoint(
    session: AsyncSession = Depends(get_db_session),
) -> CacheInvalidationResponse:
    """Remove all expired semantic cache entries."""
    deleted = await cleanup_expired_entries(session)
    return CacheInvalidationResponse(deleted_count=deleted)
