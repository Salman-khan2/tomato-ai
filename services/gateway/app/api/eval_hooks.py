"""Flag-gated evaluation hooks required by the hackathon harness (TOMATO_EVAL_MODE=true).

Endpoints:
- ``POST /api/eval/team`` — provision an isolated eval team & API key (SHA-256 hash stored only).
- ``GET /api/eval/providers`` — list exact provider names accepted by ``X-Tomato-Chaos``.

Strictly disabled (HTTP 404) whenever ``TOMATO_EVAL_MODE`` is ``false``.
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import ApiKey, Team, TeamPolicy
from app.core.security import generate_api_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/eval", tags=["Evaluation Hooks"])


def _require_eval_mode(request: Request) -> None:
    if not request.app.state.settings.tomato_eval_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


async def _get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


class EvalTeamCreateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    rpm: int = Field(default=60, gt=0, le=100000)
    budget_inr: Decimal = Field(default=Decimal("0"), ge=0)
    blocked_topics: list[str] = Field(default_factory=list)
    default_provider: Literal["openai", "gemini"] | None = None


class EvalTeamCreateResponse(BaseModel):
    api_key: str
    team_id: str
    key_prefix: str


class EvalProvidersResponse(BaseModel):
    providers: list[str]


@router.post(
    "/team",
    response_model=EvalTeamCreateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_require_eval_mode)],
)
async def create_eval_team(
    payload: EvalTeamCreateRequest,
    request: Request,
    session: AsyncSession = Depends(_get_db_session),
) -> EvalTeamCreateResponse:
    """Create a fresh evaluation team and return its Bearer key once (never logged)."""
    settings = request.app.state.settings
    suffix = uuid.uuid4().hex[:8]
    slug = f"eval-{suffix}"
    team_name = payload.name.strip() if payload.name and payload.name.strip() else f"Eval Team {suffix}"
    default_provider = payload.default_provider or settings.default_provider
    raw_key, key_prefix, key_hash = generate_api_key()

    team = Team(
        id=uuid.uuid4(),
        name=team_name,
        slug=slug,
        status="active",
    )
    policy = TeamPolicy(
        id=uuid.uuid4(),
        team=team,
        routing_policy="default",
        default_provider=default_provider,
        rpm_limit=payload.rpm,
        budget_inr=payload.budget_inr,
        blocked_topics=[t.strip() for t in payload.blocked_topics if t and t.strip()],
    )
    api_key = ApiKey(
        id=uuid.uuid4(),
        team=team,
        name="eval-key",
        key_prefix=key_prefix,
        key_hash=key_hash,
        is_active=True,
    )
    session.add_all([team, policy, api_key])
    await session.commit()

    logger.info(
        "Created eval team id=%s slug=%s prefix=%s rpm=%d budget_inr=%s",
        team.id,
        team.slug,
        key_prefix,
        payload.rpm,
        payload.budget_inr,
    )
    return EvalTeamCreateResponse(
        api_key=raw_key,
        team_id=str(team.id),
        key_prefix=key_prefix,
    )


@router.get(
    "/providers",
    response_model=EvalProvidersResponse,
    dependencies=[Depends(_require_eval_mode)],
)
async def list_eval_providers(request: Request) -> EvalProvidersResponse:
    """Return exact provider names matching X-Tomato-Chaos: fail-provider=<name>."""
    registry = request.app.state.providers
    configured = [name for name, provider in registry.all().items() if provider.is_configured]
    providers = configured if configured else list(registry.all().keys())
    return EvalProvidersResponse(providers=providers)
