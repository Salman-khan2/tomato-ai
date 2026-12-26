"""Pydantic v2 schemas for team budgets and usage reporting (M3)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class TeamBudgetUpdateRequest(BaseModel):
    monthly_token_budget: int | None = Field(default=None, ge=0)
    budget_inr: Decimal | None = Field(default=None, ge=0)
    daily_spend_limit_inr: Decimal | None = Field(default=None, ge=0)


class TeamBudgetRead(BaseModel):
    team_id: uuid.UUID
    team_name: str
    team_slug: str
    period_month: str
    period_day: str
    # Configured limits
    monthly_token_budget: int | None
    monthly_budget_inr: Decimal
    daily_spend_limit_inr: Decimal | None
    default_rpm_limit: int
    active_key_count: int
    # Consumption & active in-flight reservations
    tokens_consumed_month: int
    tokens_reserved_month: int
    remaining_tokens_month: int | None
    token_usage_percent: float | None
    spend_inr_month: Decimal
    spend_reserved_inr_month: Decimal
    remaining_inr_month: Decimal | None
    spend_usage_percent: float | None
    spend_inr_today: Decimal
    remaining_inr_today: Decimal | None
    # Usage source & pricing transparency
    provider_usage_requests: int
    estimated_usage_requests: int
    unpriced_requests: int


class UsageRecordRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    request_id: str
    team_id: uuid.UUID
    api_key_id: uuid.UUID | None
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    usage_source: str
    cost_inr: Decimal
    pricing_status: str
    status: str
    period_month: str
    period_day: str
    created_at: datetime
