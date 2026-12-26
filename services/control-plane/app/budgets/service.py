"""Business logic for team budgets, consumption summaries, and usage history (M3)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.budgets.schemas import TeamBudgetRead, TeamBudgetUpdateRequest, UsageRecordRead
from app.core.models import ApiKey, BudgetReservation, Team, TeamPolicy, UsageRecord
from app.teams.service import TeamNotFoundError


def _current_periods() -> tuple[datetime, str, str]:
    now = datetime.now(timezone.utc)
    return now, now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")


async def _build_team_budget(
    session: AsyncSession,
    team: Team,
    *,
    now: datetime,
    period_month: str,
    period_day: str,
) -> TeamBudgetRead:
    policy = team.policy
    monthly_token_budget = policy.monthly_token_budget if policy else None
    monthly_budget_inr = Decimal(str(policy.budget_inr)) if (policy and policy.budget_inr is not None) else Decimal("0.00")
    daily_limit_inr = (
        Decimal(str(policy.daily_spend_limit_inr))
        if (policy and policy.daily_spend_limit_inr is not None)
        else None
    )
    default_rpm = policy.rpm_limit if policy else 60

    active_key_count = int(
        (
            await session.execute(
                select(func.count(ApiKey.id)).where(
                    ApiKey.team_id == team.id,
                    ApiKey.is_active.is_(True),
                )
            )
        ).scalar_one()
    )

    # Monthly usage totals
    month_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                func.coalesce(func.sum(UsageRecord.cost_inr), Decimal("0")),
            ).where(
                UsageRecord.team_id == team.id,
                UsageRecord.period_month == period_month,
            )
        )
    ).one()
    tokens_consumed = int(month_row[0])
    spend_consumed = Decimal(str(month_row[1]))

    # Active unexpired reservations
    res_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(BudgetReservation.reserved_tokens), 0),
                func.coalesce(func.sum(BudgetReservation.reserved_inr), Decimal("0")),
            ).where(
                BudgetReservation.team_id == team.id,
                BudgetReservation.status == "active",
                BudgetReservation.period_month == period_month,
                BudgetReservation.expires_at >= now,
            )
        )
    ).one()
    tokens_reserved = int(res_row[0])
    spend_reserved = Decimal(str(res_row[1]))

    # Daily spend total
    spend_today = Decimal(
        str(
            (
                await session.execute(
                    select(func.coalesce(func.sum(UsageRecord.cost_inr), Decimal("0"))).where(
                        UsageRecord.team_id == team.id,
                        UsageRecord.period_day == period_day,
                    )
                )
            ).scalar_one()
        )
    )

    provider_reqs = int(
        (
            await session.execute(
                select(func.count(UsageRecord.id)).where(
                    UsageRecord.team_id == team.id,
                    UsageRecord.period_month == period_month,
                    UsageRecord.usage_source == "provider",
                )
            )
        ).scalar_one()
    )
    estimated_reqs = int(
        (
            await session.execute(
                select(func.count(UsageRecord.id)).where(
                    UsageRecord.team_id == team.id,
                    UsageRecord.period_month == period_month,
                    UsageRecord.usage_source == "estimated",
                )
            )
        ).scalar_one()
    )
    unpriced_reqs = int(
        (
            await session.execute(
                select(func.count(UsageRecord.id)).where(
                    UsageRecord.team_id == team.id,
                    UsageRecord.period_month == period_month,
                    UsageRecord.pricing_status.in_(["unconfigured", "requires_confirmation"]),
                )
            )
        ).scalar_one()
    )

    remaining_tokens: int | None = None
    token_pct: float | None = None
    if monthly_token_budget is not None and monthly_token_budget > 0:
        remaining_tokens = max(0, monthly_token_budget - tokens_consumed - tokens_reserved)
        token_pct = round(min(100.0, (tokens_consumed / monthly_token_budget) * 100.0), 2)

    remaining_inr: Decimal | None = None
    spend_pct: float | None = None
    if monthly_budget_inr > 0:
        remaining_inr = max(Decimal("0.00"), monthly_budget_inr - spend_consumed - spend_reserved)
        spend_pct = round(min(100.0, float((spend_consumed / monthly_budget_inr) * 100)), 2)

    remaining_daily: Decimal | None = None
    if daily_limit_inr is not None and daily_limit_inr > 0:
        remaining_daily = max(Decimal("0.00"), daily_limit_inr - spend_today)

    return TeamBudgetRead(
        team_id=team.id,
        team_name=team.name,
        team_slug=team.slug,
        period_month=period_month,
        period_day=period_day,
        monthly_token_budget=monthly_token_budget,
        monthly_budget_inr=monthly_budget_inr,
        daily_spend_limit_inr=daily_limit_inr,
        default_rpm_limit=default_rpm,
        active_key_count=active_key_count,
        tokens_consumed_month=tokens_consumed,
        tokens_reserved_month=tokens_reserved,
        remaining_tokens_month=remaining_tokens,
        token_usage_percent=token_pct,
        spend_inr_month=spend_consumed,
        spend_reserved_inr_month=spend_reserved,
        remaining_inr_month=remaining_inr,
        spend_usage_percent=spend_pct,
        spend_inr_today=spend_today,
        remaining_inr_today=remaining_daily,
        provider_usage_requests=provider_reqs,
        estimated_usage_requests=estimated_reqs,
        unpriced_requests=unpriced_reqs,
    )


async def list_team_budgets(session: AsyncSession) -> list[TeamBudgetRead]:
    now, period_month, period_day = _current_periods()
    teams = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).order_by(Team.created_at.desc())
        )
    ).scalars().all()
    return [
        await _build_team_budget(session, team, now=now, period_month=period_month, period_day=period_day)
        for team in teams
    ]


async def get_team_budget(session: AsyncSession, team_id: uuid.UUID) -> TeamBudgetRead:
    now, period_month, period_day = _current_periods()
    team = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).where(Team.id == team_id)
        )
    ).scalar_one_or_none()
    if team is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")
    return await _build_team_budget(session, team, now=now, period_month=period_month, period_day=period_day)


async def update_team_budget(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: TeamBudgetUpdateRequest,
) -> TeamBudgetRead:
    policy = (
        await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team_id))
    ).scalar_one_or_none()
    if policy is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    fields_set = payload.model_fields_set
    if "monthly_token_budget" in fields_set:
        policy.monthly_token_budget = payload.monthly_token_budget
    if "budget_inr" in fields_set and payload.budget_inr is not None:
        policy.budget_inr = payload.budget_inr
    if "daily_spend_limit_inr" in fields_set:
        policy.daily_spend_limit_inr = payload.daily_spend_limit_inr

    await session.commit()
    return await get_team_budget(session, team_id)


async def list_team_usage(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[UsageRecordRead]:
    team_exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
    if team_exists is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    stmt = (
        select(UsageRecord)
        .where(UsageRecord.team_id == team_id)
        .order_by(UsageRecord.created_at.desc())
        .limit(min(max(1, limit), 200))
        .offset(max(0, offset))
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [UsageRecordRead.model_validate(row) for row in rows]
