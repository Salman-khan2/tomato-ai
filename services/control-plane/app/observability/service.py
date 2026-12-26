"""Database-aggregated observability analytics and team-isolated trace queries (M7).

All timestamps are normalized to UTC ISO 8601. Empty datasets return safe zero/null values
with zero divide-by-zero errors. Unconfigured pricing is never reported as confirmed zero cost.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import RequestTrace, Team
from app.observability.schemas import (
    ObservabilitySummary,
    ProviderAnalyticsItem,
    TimeBucketPoint,
    TraceDetail,
    TraceListItem,
    TraceListResponse,
)
from app.teams.service import TeamNotFoundError


def _ensure_utc(dt: datetime | None, default: datetime) -> datetime:
    if dt is None:
        return default
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _pct(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round((num / den) * 100.0, 2)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    if len(values) < 2:
        return round(values[0], 2) if pct == 50.0 else None
    if pct >= 99.0 and len(values) < 10:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(k)
    high = math.ceil(k)
    if low == high:
        return round(ordered[int(k)], 2)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (k - low), 2)


async def _assert_team(session: AsyncSession, team_id: uuid.UUID) -> None:
    exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
    if exists is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")


def _base_conditions(
    *,
    team_id: uuid.UUID,
    start: datetime,
    end: datetime,
    provider: str | None = None,
    model: str | None = None,
    status_filter: str | None = None,
    eval_run_id: uuid.UUID | None = None,
):
    conds = [
        RequestTrace.team_id == team_id,
        RequestTrace.timestamp >= start,
        RequestTrace.timestamp <= end,
    ]
    if provider:
        conds.append(RequestTrace.selected_provider == provider.strip().lower())
    if model:
        conds.append(RequestTrace.selected_model == model.strip())
    if status_filter:
        conds.append(RequestTrace.status == status_filter.strip().lower())
    if eval_run_id:
        conds.append(RequestTrace.eval_run_id == eval_run_id)
    return and_(*conds)


async def _compute_percentiles(
    session: AsyncSession,
    where_clause,
    total_count: int,
) -> tuple[float | None, float | None, float | None]:
    if total_count == 0:
        return None, None, None
    dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
    if dialect == "postgresql":
        row = (
            await session.execute(
                select(
                    func.percentile_cont(0.50).within_group(RequestTrace.duration_ms),
                    func.percentile_cont(0.95).within_group(RequestTrace.duration_ms),
                    func.percentile_cont(0.99).within_group(RequestTrace.duration_ms),
                ).where(where_clause)
            )
        ).one()
        return (
            round(float(row[0]), 2) if row[0] is not None else None,
            round(float(row[1]), 2) if (row[1] is not None and total_count >= 2) else None,
            round(float(row[2]), 2) if (row[2] is not None and total_count >= 10) else None,
        )
    # SQLite fallback: fetch only the scalar duration_ms column (bounded by indexed time filter).
    durations = [
        float(v)
        for v in (
            await session.execute(select(RequestTrace.duration_ms).where(where_clause))
        ).scalars().all()
    ]
    return (
        _percentile(durations, 50.0),
        _percentile(durations, 95.0),
        _percentile(durations, 99.0),
    )


async def get_observability_summary(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> ObservabilitySummary:
    await _assert_team(session, team_id)
    now = datetime.now(timezone.utc)
    range_end = _ensure_utc(end, now)
    range_start = _ensure_utc(start, range_end - timedelta(hours=24))
    where_clause = _base_conditions(
        team_id=team_id, start=range_start, end=range_end, provider=provider, model=model
    )

    row = (
        await session.execute(
            select(
                func.count(RequestTrace.id),
                func.coalesce(func.sum(case((RequestTrace.status == "success", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.status != "success", 1), else_=0)), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (and_(RequestTrace.http_status >= 400, RequestTrace.http_status < 500), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(func.sum(case((RequestTrace.http_status >= 500, 1), else_=0)), 0),
                func.avg(RequestTrace.duration_ms),
                func.avg(RequestTrace.provider_duration_ms),
                func.avg(RequestTrace.gateway_overhead_ms),
                func.coalesce(func.sum(RequestTrace.input_tokens), 0),
                func.coalesce(func.sum(RequestTrace.output_tokens), 0),
                func.coalesce(func.sum(RequestTrace.total_tokens), 0),
                func.coalesce(func.sum(case((RequestTrace.usage_source == "provider", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.usage_source == "estimated", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.usage_source == "unavailable", 1), else_=0)), 0),
                func.sum(RequestTrace.cost_inr),
                func.coalesce(
                    func.sum(case((RequestTrace.pricing_status == "unconfigured", 1), else_=0)), 0
                ),
                func.coalesce(func.sum(case((RequestTrace.cache_outcome == "hit", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.cache_outcome == "miss", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.cache_outcome == "bypass", 1), else_=0)), 0),
                func.coalesce(func.sum(RequestTrace.cache_savings_estimate_inr), 0),
                func.coalesce(func.sum(case((RequestTrace.fallback_used.is_(True), 1), else_=0)), 0),
                func.coalesce(func.sum(RequestTrace.retry_count), 0),
                func.coalesce(
                    func.sum(case((RequestTrace.status == "guardrail_blocked", 1), else_=0)), 0
                ),
                func.coalesce(func.sum(case((RequestTrace.pii_detected.is_(True), 1), else_=0)), 0),
                func.coalesce(
                    func.sum(
                        case(
                            (RequestTrace.prompt_injection_outcome.in_(["blocked", "flagged"]), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(case((RequestTrace.json_schema_outcome == "repaired", 1), else_=0)), 0
                ),
            ).where(where_clause)
        )
    ).one()

    total = int(row[0] or 0)
    ok_count = int(row[1] or 0)
    fail_count = int(row[2] or 0)
    cache_hits = int(row[16] or 0)
    cache_misses = int(row[17] or 0)
    cache_lookups = cache_hits + cache_misses
    window_minutes = max((range_end - range_start).total_seconds() / 60.0, 1.0)
    p50, p95, p99 = await _compute_percentiles(session, where_clause, total)

    return ObservabilitySummary(
        team_id=team_id,
        range_start=range_start,
        range_end=range_end,
        total_requests=total,
        successful_requests=ok_count,
        failed_requests=fail_count,
        http_4xx_count=int(row[3] or 0),
        http_5xx_count=int(row[4] or 0),
        success_rate_percent=_pct(ok_count, total),
        error_rate_percent=_pct(fail_count, total),
        requests_per_minute=round(total / window_minutes, 3) if total > 0 else 0.0,
        avg_latency_ms=round(float(row[5]), 2) if row[5] is not None else None,
        p50_latency_ms=p50,
        p95_latency_ms=p95,
        p99_latency_ms=p99,
        avg_provider_latency_ms=round(float(row[6]), 2) if row[6] is not None else None,
        avg_gateway_overhead_ms=round(float(row[7]), 2) if row[7] is not None else None,
        total_input_tokens=int(row[8] or 0),
        total_output_tokens=int(row[9] or 0),
        total_tokens=int(row[10] or 0),
        provider_usage_requests=int(row[11] or 0),
        estimated_usage_requests=int(row[12] or 0),
        unavailable_usage_requests=int(row[13] or 0),
        total_spend_inr=Decimal(str(row[14])) if row[14] is not None else None,
        unconfigured_pricing_requests=int(row[15] or 0),
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        cache_bypasses=int(row[18] or 0),
        cache_hit_rate_percent=_pct(cache_hits, cache_lookups),
        cache_savings_estimate_inr=Decimal(str(row[19] or 0)),
        fallback_count=int(row[20] or 0),
        retry_count=int(row[21] or 0),
        guardrail_blocked_count=int(row[22] or 0),
        pii_redacted_count=int(row[23] or 0),
        prompt_injection_count=int(row[24] or 0),
        json_schema_repair_count=int(row[25] or 0),
    )


async def get_time_series(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> list[TimeBucketPoint]:
    """Return hourly bucketed metrics safe for both PostgreSQL and SQLite."""
    await _assert_team(session, team_id)
    now = datetime.now(timezone.utc)
    range_end = _ensure_utc(end, now)
    range_start = _ensure_utc(start, range_end - timedelta(hours=24))
    where_clause = _base_conditions(
        team_id=team_id, start=range_start, end=range_end, provider=provider, model=model
    )

    dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
    if dialect == "postgresql":
        bucket_expr = func.to_char(func.date_trunc("hour", RequestTrace.timestamp), 'YYYY-MM-DD"T"HH24:00:00"Z"')
    else:
        bucket_expr = func.strftime("%Y-%m-%dT%H:00:00Z", RequestTrace.timestamp)

    rows = (
        await session.execute(
            select(
                bucket_expr.label("bucket"),
                func.count(RequestTrace.id),
                func.coalesce(func.sum(case((RequestTrace.status == "success", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.status != "success", 1), else_=0)), 0),
                func.avg(RequestTrace.duration_ms),
                func.sum(RequestTrace.cost_inr),
                func.coalesce(func.sum(case((RequestTrace.cache_outcome == "hit", 1), else_=0)), 0),
                func.coalesce(func.sum(case((RequestTrace.cache_outcome == "miss", 1), else_=0)), 0),
            )
            .where(where_clause)
            .group_by(bucket_expr)
            .order_by(bucket_expr.asc())
        )
    ).all()

    # Fetch only (bucket, duration_ms) for per-bucket p95.
    lat_rows = (
        await session.execute(
            select(bucket_expr, RequestTrace.duration_ms).where(where_clause)
        )
    ).all()
    bucket_latencies: dict[str, list[float]] = defaultdict(list)
    for b, dur in lat_rows:
        if b is not None and dur is not None:
            bucket_latencies[str(b)].append(float(dur))

    return [
        TimeBucketPoint(
            bucket=str(r[0]),
            total_requests=int(r[1] or 0),
            successful_requests=int(r[2] or 0),
            failed_requests=int(r[3] or 0),
            error_rate_percent=_pct(int(r[3] or 0), int(r[1] or 0)),
            avg_latency_ms=round(float(r[4]), 2) if r[4] is not None else None,
            p95_latency_ms=_percentile(bucket_latencies.get(str(r[0]), []), 95.0),
            spend_inr=Decimal(str(r[5])) if r[5] is not None else None,
            cache_hits=int(r[6] or 0),
            cache_misses=int(r[7] or 0),
        )
        for r in rows
    ]


async def get_provider_analytics(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[ProviderAnalyticsItem]:
    await _assert_team(session, team_id)
    now = datetime.now(timezone.utc)
    range_end = _ensure_utc(end, now)
    range_start = _ensure_utc(start, range_end - timedelta(hours=24))
    where_clause = _base_conditions(team_id=team_id, start=range_start, end=range_end)

    # Compute COALESCE labels once in a subquery so PostgreSQL never sees mismatched
    # bind parameters between SELECT and GROUP BY expressions.
    provider_traces = (
        select(
            func.coalesce(RequestTrace.selected_provider, "none").label("provider"),
            func.coalesce(RequestTrace.selected_model, RequestTrace.requested_model).label("model"),
            RequestTrace.id.label("id"),
            RequestTrace.status.label("status"),
            RequestTrace.duration_ms.label("duration_ms"),
            RequestTrace.fallback_used.label("fallback_used"),
            RequestTrace.retry_count.label("retry_count"),
            RequestTrace.total_tokens.label("total_tokens"),
            RequestTrace.cost_inr.label("cost_inr"),
            RequestTrace.pricing_status.label("pricing_status"),
        )
        .where(where_clause)
        .subquery("provider_traces")
    )

    rows = (
        await session.execute(
            select(
                provider_traces.c.provider,
                provider_traces.c.model,
                func.count(provider_traces.c.id),
                func.coalesce(func.sum(case((provider_traces.c.status == "success", 1), else_=0)), 0),
                func.coalesce(func.sum(case((provider_traces.c.status != "success", 1), else_=0)), 0),
                func.avg(provider_traces.c.duration_ms),
                func.coalesce(
                    func.sum(case((provider_traces.c.fallback_used.is_(True), 1), else_=0)), 0
                ),
                func.coalesce(func.sum(provider_traces.c.retry_count), 0),
                func.coalesce(func.sum(provider_traces.c.total_tokens), 0),
                func.sum(provider_traces.c.cost_inr),
                func.coalesce(
                    func.sum(case((provider_traces.c.pricing_status == "unconfigured", 1), else_=0)),
                    0,
                ),
            )
            .group_by(provider_traces.c.provider, provider_traces.c.model)
            .order_by(
                func.count(provider_traces.c.id).desc(),
                provider_traces.c.provider.asc(),
                provider_traces.c.model.asc(),
            )
        )
    ).all()

    return [
        ProviderAnalyticsItem(
            provider=str(r[0]),
            model=str(r[1]),
            total_requests=int(r[2] or 0),
            successful_requests=int(r[3] or 0),
            failed_requests=int(r[4] or 0),
            failure_rate_percent=_pct(int(r[4] or 0), int(r[2] or 0)),
            avg_latency_ms=round(float(r[5]), 2) if r[5] is not None else None,
            fallback_count=int(r[6] or 0),
            retry_count=int(r[7] or 0),
            total_tokens=int(r[8] or 0),
            spend_inr=Decimal(str(r[9])) if r[9] is not None else None,
            unconfigured_pricing_requests=int(r[10] or 0),
        )
        for r in rows
    ]


async def list_traces(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    provider: str | None = None,
    model: str | None = None,
    status_filter: str | None = None,
    request_id: str | None = None,
    eval_run_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> TraceListResponse:
    await _assert_team(session, team_id)
    now = datetime.now(timezone.utc)
    range_end = _ensure_utc(end, now)
    range_start = _ensure_utc(start, range_end - timedelta(days=7))
    where_clause = _base_conditions(
        team_id=team_id,
        start=range_start,
        end=range_end,
        provider=provider,
        model=model,
        status_filter=status_filter,
        eval_run_id=eval_run_id,
    )
    if request_id and request_id.strip():
        where_clause = and_(where_clause, RequestTrace.request_id.contains(request_id.strip()))

    total = int((await session.execute(select(func.count(RequestTrace.id)).where(where_clause))).scalar() or 0)
    rows = (
        await session.execute(
            select(RequestTrace)
            .where(where_clause)
            .order_by(RequestTrace.timestamp.desc())
            .limit(min(max(limit, 1), 200))
            .offset(max(offset, 0))
        )
    ).scalars().all()
    return TraceListResponse(
        items=[TraceListItem.model_validate(r) for r in rows],
        total=total,
        limit=min(max(limit, 1), 200),
        offset=max(offset, 0),
    )


async def get_trace_detail(
    session: AsyncSession,
    team_id: uuid.UUID,
    request_id: str,
) -> TraceDetail | None:
    """Strictly team-isolated trace lookup — cross-team queries return None (404)."""
    await _assert_team(session, team_id)
    row = (
        await session.execute(
            select(RequestTrace).where(
                RequestTrace.team_id == team_id,
                RequestTrace.request_id == request_id.strip(),
            )
        )
    ).scalar_one_or_none()
    return TraceDetail.model_validate(row) if row is not None else None


async def cleanup_old_traces(session: AsyncSession, retention_days: int) -> tuple[int, datetime]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, retention_days))
    result = await session.execute(delete(RequestTrace).where(RequestTrace.timestamp < cutoff))
    await session.commit()
    return int(result.rowcount or 0), cutoff
