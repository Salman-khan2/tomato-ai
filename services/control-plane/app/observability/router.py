"""HTTP routes for M7 Observability, Distributed Traces & Queue Health."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.observability.schemas import (
    ObservabilitySummary,
    ProviderAnalyticsItem,
    QueueHealthResponse,
    RetentionCleanupResponse,
    TimeBucketPoint,
    TraceDetail,
    TraceListResponse,
)
from app.observability.service import (
    cleanup_old_traces,
    get_observability_summary,
    get_provider_analytics,
    get_time_series,
    get_trace_detail,
    list_traces,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(tags=["Observability"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.get("/api/teams/{team_id}/observability/summary", response_model=ObservabilitySummary)
async def observability_summary_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> ObservabilitySummary:
    try:
        return await get_observability_summary(
            session, team_id, start=start, end=end, provider=provider, model=model
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/observability/traffic", response_model=list[TimeBucketPoint])
async def observability_traffic_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> list[TimeBucketPoint]:
    try:
        return await get_time_series(
            session, team_id, start=start, end=end, provider=provider, model=model
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/observability/latency", response_model=list[TimeBucketPoint])
async def observability_latency_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> list[TimeBucketPoint]:
    try:
        return await get_time_series(
            session, team_id, start=start, end=end, provider=provider, model=model
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/observability/cost", response_model=list[TimeBucketPoint])
async def observability_cost_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> list[TimeBucketPoint]:
    try:
        return await get_time_series(
            session, team_id, start=start, end=end, provider=provider, model=model
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/api/teams/{team_id}/observability/providers", response_model=list[ProviderAnalyticsItem]
)
async def observability_providers_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> list[ProviderAnalyticsItem]:
    try:
        return await get_provider_analytics(session, team_id, start=start, end=end)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/traces", response_model=TraceListResponse)
async def list_traces_endpoint(
    team_id: uuid.UUID,
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    provider: str | None = Query(default=None),
    model: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    request_id: str | None = Query(default=None),
    eval_run_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> TraceListResponse:
    try:
        return await list_traces(
            session,
            team_id,
            start=start,
            end=end,
            provider=provider,
            model=model,
            status_filter=status_filter,
            request_id=request_id,
            eval_run_id=eval_run_id,
            limit=limit,
            offset=offset,
        )
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/teams/{team_id}/traces/{request_id}", response_model=TraceDetail)
async def get_trace_detail_endpoint(
    team_id: uuid.UUID,
    request_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> TraceDetail:
    try:
        detail = await get_trace_detail(session, team_id, request_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trace '{request_id}' not found for this team.",
        )
    return detail


@router.get("/api/observability/health")
async def observability_health_endpoint(request: Request) -> dict[str, Any]:
    db_ok, db_detail = await request.app.state.db.check_health()
    redis_ok, redis_detail = await request.app.state.redis.check_health()
    return {
        "status": "ok" if (db_ok and redis_ok) else "degraded",
        "database": {"status": "ok" if db_ok else "error", "detail": db_detail},
        "redis": {"status": "ok" if redis_ok else "error", "detail": redis_detail},
    }


@router.get("/api/observability/queue", response_model=QueueHealthResponse)
async def observability_queue_endpoint(request: Request) -> QueueHealthResponse:
    settings = request.app.state.settings
    redis_client = getattr(request.app.state.redis, "client", None)
    stream_key = settings.trace_stream_key
    dlq_key = settings.trace_dlq_key
    group = settings.trace_consumer_group

    if redis_client is None:
        return QueueHealthResponse(
            stream_key=stream_key,
            dlq_key=dlq_key,
            consumer_group=group,
            stream_length=None,
            dlq_length=None,
            pending_count=None,
            redis_available=False,
        )

    try:
        stream_len = int(await redis_client.xlen(stream_key))
        dlq_len = int(await redis_client.xlen(dlq_key))
        pending_count = 0
        try:
            pending_info = await redis_client.xpending(stream_key, group)
            if isinstance(pending_info, dict):
                pending_count = int(pending_info.get("pending") or 0)
            elif isinstance(pending_info, (list, tuple)) and pending_info:
                pending_count = int(pending_info[0] or 0)
        except Exception:
            pending_count = 0
        raw_stats = await redis_client.hgetall("tomato:traces:worker_stats")
        return QueueHealthResponse(
            stream_key=stream_key,
            dlq_key=dlq_key,
            consumer_group=group,
            stream_length=stream_len,
            dlq_length=dlq_len,
            pending_count=pending_count,
            redis_available=True,
            worker_stats=dict(raw_stats or {}),
        )
    except Exception:
        return QueueHealthResponse(
            stream_key=stream_key,
            dlq_key=dlq_key,
            consumer_group=group,
            stream_length=None,
            dlq_length=None,
            pending_count=None,
            redis_available=False,
        )


@router.post("/api/observability/retention/cleanup", response_model=RetentionCleanupResponse)
async def cleanup_traces_endpoint(
    request: Request,
    retention_days: int | None = Query(default=None, ge=1, le=365),
    session: AsyncSession = Depends(get_db_session),
) -> RetentionCleanupResponse:
    days = retention_days or request.app.state.settings.trace_retention_days
    deleted, cutoff = await cleanup_old_traces(session, days)
    return RetentionCleanupResponse(
        retention_days=days,
        deleted_count=deleted,
        cutoff=cutoff,
    )
