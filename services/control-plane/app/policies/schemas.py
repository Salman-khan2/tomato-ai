"""Pydantic v2 schemas for team routing policy management (M2)."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

RoutingPolicyName = Literal[
    "default",
    "best_quality",
    "cost_optimized",
    "latency_optimized",
    "reliability_first",
    "openai_only",
    "gemini_only",
]


class TeamPolicyUpdateRequest(BaseModel):
    routing_policy: RoutingPolicyName | None = None
    default_provider: Literal["openai", "gemini"] | None = None
    rpm_limit: int | None = Field(default=None, gt=0, le=100000)
    budget_inr: Decimal | None = Field(default=None, ge=0)
    blocked_topics: list[str] | None = None
