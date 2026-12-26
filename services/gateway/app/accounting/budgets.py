"""Atomic per-team budget reservation, reconciliation, release, and recovery (M3).

Concurrency model:
- PostgreSQL: acquires a per-team row lock (``SELECT id FROM teams WHERE id = :id FOR UPDATE``)
  inside the reservation transaction. Different teams never block each other.
- SQLite (unit/integration tests): uses an in-process per-team ``asyncio.Lock`` since
  SQLite lacks ``SELECT ... FOR UPDATE``.
- Stale active reservations whose ``expires_at`` has passed are automatically marked
  ``expired`` inside ``reserve_budget`` (and via ``expire_stale_reservations``) so
  crashed workers can never permanently lock a team's budget.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounting.pricing import PricingRegistry
from app.accounting.tokens import TokenUsage
from app.core.models import BudgetReservation, Team, TeamPolicy, UsageRecord

logger = logging.getLogger(__name__)

# Per-team asyncio locks used only when running on SQLite (which ignores FOR UPDATE).
_SQLITE_TEAM_LOCKS: dict[str, asyncio.Lock] = {}


def _get_sqlite_lock(team_id: uuid.UUID) -> asyncio.Lock:
    key = str(team_id)
    lock = _SQLITE_TEAM_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_TEAM_LOCKS[key] = lock
    return lock


def _current_periods(now: datetime | None = None) -> tuple[datetime, str, str]:
    ts = now or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts, ts.strftime("%Y-%m"), ts.strftime("%Y-%m-%d")


class BudgetExceededError(Exception):
    """Raised when a request would exceed a team's token, monthly INR, or daily INR budget."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "budget_exceeded",
        limit_type: str = "monthly_inr",
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.limit_type = limit_type
        self.retry_after_seconds = retry_after_seconds


class PricingUnavailableError(Exception):
    """Raised when an INR budget is enabled but safe cost reservation is impossible."""

    def __init__(self, message: str, *, code: str = "pricing_unavailable") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class ReservationHandle:
    reservation_id: uuid.UUID
    request_id: str
    team_id: uuid.UUID
    api_key_id: uuid.UUID
    reserved_tokens: int
    reserved_inr: Decimal
    period_month: str
    period_day: str


@dataclass(frozen=True)
class ReconciliationResult:
    request_id: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    usage_source: str
    cost_inr: Decimal
    pricing_status: str
    status: str


class BudgetManager:
    """Manages atomic reserve -> reconcile / release lifecycles against PostgreSQL/SQLite."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        pricing: PricingRegistry,
        *,
        reservation_ttl_seconds: int = 120,
    ) -> None:
        self._session_factory = session_factory
        self._pricing = pricing
        self._reservation_ttl_seconds = max(15, reservation_ttl_seconds)

    async def expire_stale_reservations(
        self,
        session: AsyncSession,
        *,
        team_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> int:
        """Transition expired active reservations to ``expired`` so budget is reclaimed."""
        ts = now or datetime.now(timezone.utc)
        stmt = (
            update(BudgetReservation)
            .where(
                BudgetReservation.status == "active",
                BudgetReservation.expires_at < ts,
            )
            .values(status="expired", updated_at=ts)
        )
        if team_id is not None:
            stmt = stmt.where(BudgetReservation.team_id == team_id)
        result = await session.execute(stmt)
        return int(result.rowcount or 0)

    async def reserve(
        self,
        *,
        request_id: str,
        team_id: uuid.UUID,
        api_key_id: uuid.UUID,
        provider: str,
        model: str,
        estimated_input_tokens: int,
        reserved_output_tokens: int,
        candidate_targets: list[tuple[str, str]] | None = None,
        now: datetime | None = None,
    ) -> ReservationHandle:
        """Atomically check team budgets and reserve estimated tokens & INR spend.

        Financial-safety invariant:
        When an INR budget (monthly or daily) is enabled on the team policy, every
        eligible candidate model must have configured pricing so safe reservation is
        possible; otherwise ``PricingUnavailableError`` (HTTP 503) is raised.
        When multiple candidate models are eligible for failover, the conservative
        maximum estimated INR cost is reserved.
        """
        reserved_tokens = max(0, estimated_input_tokens) + max(0, reserved_output_tokens)
        targets = candidate_targets if candidate_targets else [(provider, model)]
        cost_estimates = [
            self._pricing.calculate_cost(
                provider=cand_provider,
                model=cand_model,
                input_tokens=estimated_input_tokens,
                output_tokens=reserved_output_tokens,
            )
            for cand_provider, cand_model in targets
        ]
        any_unconfigured = any(est.pricing_status == "unconfigured" for est in cost_estimates)
        reserved_inr = max((est.cost_inr for est in cost_estimates), default=Decimal("0.000000"))

        ts, period_month, period_day = _current_periods(now)
        expires_at = ts + timedelta(seconds=self._reservation_ttl_seconds)

        async def _execute_in_session() -> ReservationHandle:
            async with self._session_factory() as session:
                is_postgres = session.bind is not None and session.bind.dialect.name == "postgresql"
                if is_postgres:
                    await session.execute(
                        select(Team.id).where(Team.id == team_id).with_for_update()
                    )

                await self.expire_stale_reservations(session, team_id=team_id, now=ts)

                policy = (
                    await session.execute(
                        select(TeamPolicy).where(TeamPolicy.team_id == team_id)
                    )
                ).scalar_one_or_none()

                if policy is not None:
                    has_monthly_inr_cap = (
                        policy.budget_inr is not None and Decimal(str(policy.budget_inr)) > 0
                    )
                    has_daily_inr_cap = (
                        policy.daily_spend_limit_inr is not None
                        and Decimal(str(policy.daily_spend_limit_inr)) > 0
                    )
                    if (has_monthly_inr_cap or has_daily_inr_cap) and any_unconfigured:
                        missing = [
                            f"{cp}/{cm}"
                            for (cp, cm), est in zip(targets, cost_estimates, strict=False)
                            if est.pricing_status == "unconfigured"
                        ]
                        raise PricingUnavailableError(
                            f"Cannot safely reserve INR budget because pricing is unconfigured for: "
                            f"{', '.join(missing)}."
                        )

                    await self._enforce_limits(
                        session,
                        team_id=team_id,
                        policy=policy,
                        period_month=period_month,
                        period_day=period_day,
                        reserved_tokens=reserved_tokens,
                        reserved_inr=reserved_inr,
                    )

                reservation = BudgetReservation(
                    id=uuid.uuid4(),
                    request_id=request_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    reserved_tokens=reserved_tokens,
                    reserved_inr=reserved_inr,
                    status="active",
                    period_month=period_month,
                    period_day=period_day,
                    expires_at=expires_at,
                )
                session.add(reservation)
                await session.commit()

                return ReservationHandle(
                    reservation_id=reservation.id,
                    request_id=request_id,
                    team_id=team_id,
                    api_key_id=api_key_id,
                    reserved_tokens=reserved_tokens,
                    reserved_inr=reserved_inr,
                    period_month=period_month,
                    period_day=period_day,
                )

        # Inspect engine dialect from session_factory without opening a throwaway connection.
        bound_engine = self._session_factory.kw.get("bind")
        dialect = bound_engine.dialect.name if bound_engine is not None else ""
        if dialect == "postgresql":
            return await _execute_in_session()

        async with _get_sqlite_lock(team_id):
            return await _execute_in_session()

    async def _enforce_limits(
        self,
        session: AsyncSession,
        *,
        team_id: uuid.UUID,
        policy: TeamPolicy,
        period_month: str,
        period_day: str,
        reserved_tokens: int,
        reserved_inr: Decimal,
    ) -> None:
        # Monthly consumed usage + active in-flight reservations
        month_usage_row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.cost_inr), Decimal("0")),
                ).where(
                    UsageRecord.team_id == team_id,
                    UsageRecord.period_month == period_month,
                )
            )
        ).one()
        month_res_row = (
            await session.execute(
                select(
                    func.coalesce(func.sum(BudgetReservation.reserved_tokens), 0),
                    func.coalesce(func.sum(BudgetReservation.reserved_inr), Decimal("0")),
                ).where(
                    BudgetReservation.team_id == team_id,
                    BudgetReservation.status == "active",
                    BudgetReservation.period_month == period_month,
                )
            )
        ).one()

        month_tokens = int(month_usage_row[0]) + int(month_res_row[0])
        month_inr = Decimal(str(month_usage_row[1])) + Decimal(str(month_res_row[1]))

        if policy.monthly_token_budget is not None and policy.monthly_token_budget > 0:
            if month_tokens + reserved_tokens > policy.monthly_token_budget:
                remaining = max(0, policy.monthly_token_budget - month_tokens)
                raise BudgetExceededError(
                    f"Monthly token budget exceeded (limit={policy.monthly_token_budget}, "
                    f"remaining={remaining}, requested_reserve={reserved_tokens}).",
                    code="token_budget_exceeded",
                    limit_type="monthly_tokens",
                )

        monthly_inr_limit = Decimal(str(policy.budget_inr)) if policy.budget_inr is not None else Decimal("0")
        if monthly_inr_limit > 0 and month_inr + reserved_inr > monthly_inr_limit:
            remaining = max(Decimal("0"), monthly_inr_limit - month_inr)
            raise BudgetExceededError(
                f"Monthly INR budget exceeded (limit=₹{monthly_inr_limit:.2f}, "
                f"remaining=₹{remaining:.4f}, requested_reserve=₹{reserved_inr:.4f}).",
                code="budget_exceeded",
                limit_type="monthly_inr",
            )

        if policy.daily_spend_limit_inr is not None and Decimal(str(policy.daily_spend_limit_inr)) > 0:
            daily_limit = Decimal(str(policy.daily_spend_limit_inr))
            day_usage = (
                await session.execute(
                    select(func.coalesce(func.sum(UsageRecord.cost_inr), Decimal("0"))).where(
                        UsageRecord.team_id == team_id,
                        UsageRecord.period_day == period_day,
                    )
                )
            ).scalar_one()
            day_reserved = (
                await session.execute(
                    select(func.coalesce(func.sum(BudgetReservation.reserved_inr), Decimal("0"))).where(
                        BudgetReservation.team_id == team_id,
                        BudgetReservation.status == "active",
                        BudgetReservation.period_day == period_day,
                    )
                )
            ).scalar_one()
            day_total = Decimal(str(day_usage)) + Decimal(str(day_reserved))
            if day_total + reserved_inr > daily_limit:
                remaining = max(Decimal("0"), daily_limit - day_total)
                raise BudgetExceededError(
                    f"Daily INR spending limit exceeded (limit=₹{daily_limit:.2f}, "
                    f"remaining=₹{remaining:.4f}, requested_reserve=₹{reserved_inr:.4f}).",
                    code="daily_budget_exceeded",
                    limit_type="daily_inr",
                )

    async def reconcile(
        self,
        handle: ReservationHandle,
        *,
        provider: str,
        model: str,
        usage: TokenUsage | None,
        status: str = "completed",
    ) -> ReconciliationResult:
        """Idempotently reconcile an active reservation against actual/estimated usage."""
        effective_usage = usage or TokenUsage(
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            usage_source="unavailable",
        )
        cost = self._pricing.calculate_cost(
            provider=provider,
            model=model,
            input_tokens=effective_usage.input_tokens,
            output_tokens=effective_usage.output_tokens,
        )

        async with self._session_factory() as session:
            # Guard against double-counting if reconcile is called twice for same request_id.
            existing = (
                await session.execute(
                    select(UsageRecord).where(UsageRecord.request_id == handle.request_id)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return ReconciliationResult(
                    request_id=existing.request_id,
                    input_tokens=existing.input_tokens,
                    output_tokens=existing.output_tokens,
                    total_tokens=existing.total_tokens,
                    usage_source=existing.usage_source,
                    cost_inr=Decimal(str(existing.cost_inr)),
                    pricing_status=existing.pricing_status,
                    status=existing.status,
                )

            now = datetime.now(timezone.utc)
            await session.execute(
                update(BudgetReservation)
                .where(
                    BudgetReservation.id == handle.reservation_id,
                    BudgetReservation.status == "active",
                )
                .values(
                    status="reconciled",
                    actual_tokens=effective_usage.total_tokens,
                    actual_inr=cost.cost_inr,
                    updated_at=now,
                )
            )

            record = UsageRecord(
                id=uuid.uuid4(),
                request_id=handle.request_id,
                team_id=handle.team_id,
                api_key_id=handle.api_key_id,
                provider=provider,
                model=model,
                input_tokens=effective_usage.input_tokens,
                output_tokens=effective_usage.output_tokens,
                total_tokens=effective_usage.total_tokens,
                usage_source=effective_usage.usage_source,
                cost_inr=cost.cost_inr,
                pricing_status=cost.pricing_status,
                status=status,
                period_month=handle.period_month,
                period_day=handle.period_day,
            )
            session.add(record)
            try:
                await session.commit()
            except IntegrityError:
                # Concurrent duplicate reconcile call: return already-recorded usage row.
                await session.rollback()
                existing_after_race = (
                    await session.execute(
                        select(UsageRecord).where(UsageRecord.request_id == handle.request_id)
                    )
                ).scalar_one()
                return ReconciliationResult(
                    request_id=existing_after_race.request_id,
                    input_tokens=existing_after_race.input_tokens,
                    output_tokens=existing_after_race.output_tokens,
                    total_tokens=existing_after_race.total_tokens,
                    usage_source=existing_after_race.usage_source,
                    cost_inr=Decimal(str(existing_after_race.cost_inr)),
                    pricing_status=existing_after_race.pricing_status,
                    status=existing_after_race.status,
                )

            return ReconciliationResult(
                request_id=handle.request_id,
                input_tokens=effective_usage.input_tokens,
                output_tokens=effective_usage.output_tokens,
                total_tokens=effective_usage.total_tokens,
                usage_source=effective_usage.usage_source,
                cost_inr=cost.cost_inr,
                pricing_status=cost.pricing_status,
                status=status,
            )

    async def release(self, handle: ReservationHandle) -> None:
        """Idempotently release an active reservation after provider failure/abort."""
        try:
            async with self._session_factory() as session:
                await session.execute(
                    update(BudgetReservation)
                    .where(
                        BudgetReservation.id == handle.reservation_id,
                        BudgetReservation.status == "active",
                    )
                    .values(status="released", updated_at=datetime.now(timezone.utc))
                )
                await session.commit()
        except Exception as exc:
            logger.error(
                "Failed to release budget reservation request_id=%s error=%s",
                handle.request_id,
                type(exc).__name__,
            )
