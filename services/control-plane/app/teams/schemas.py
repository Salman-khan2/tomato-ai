"""Pydantic v2 schemas for team management."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class TeamPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    routing_policy: str
    default_provider: Literal["openai", "gemini"]
    rpm_limit: int
    budget_inr: Decimal
    monthly_token_budget: int | None = None
    daily_spend_limit_inr: Decimal | None = None
    blocked_topics: list[str]
    created_at: datetime
    updated_at: datetime


class TeamCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=2, max_length=100)
    default_provider: Literal["openai", "gemini"] = "openai"
    routing_policy: str = Field(default="default", min_length=1, max_length=50)
    rpm_limit: int = Field(default=60, gt=0, le=100000)
    budget_inr: Decimal = Field(default=Decimal("0.00"), ge=0)
    blocked_topics: list[str] = Field(default_factory=list)
    initial_key_name: str = Field(default="default", min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 2:
            raise ValueError("Team name must be at least 2 characters.")
        return stripped

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not SLUG_PATTERN.match(normalized):
            raise ValueError("Slug must contain lowercase letters, numbers, and hyphens only.")
        return normalized


class InitialApiKeySummary(BaseModel):
    """Returned ONCE during team creation. Never exposed again."""

    id: uuid.UUID
    name: str
    key_prefix: str
    api_key: str
    created_at: datetime


class TeamRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: Literal["active", "inactive", "suspended"]
    created_at: datetime
    updated_at: datetime
    policy: TeamPolicyRead | None = None
    active_key_count: int = 0


class TeamCreateResponse(TeamRead):
    """Response for POST /api/teams including the one-time initial API key."""

    initial_api_key: InitialApiKeySummary
