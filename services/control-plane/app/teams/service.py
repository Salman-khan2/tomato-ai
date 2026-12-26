"""Business logic for creating and querying teams."""

from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.models import ApiKey, Team, TeamPolicy
from app.core.security import generate_api_key
from app.teams.schemas import (
    InitialApiKeySummary,
    TeamCreateRequest,
    TeamCreateResponse,
    TeamPolicyRead,
    TeamRead,
)


class TeamConflictError(Exception):
    """Raised when a team slug already exists."""


class TeamNotFoundError(Exception):
    """Raised when a requested team ID does not exist."""


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug[:100] or "team"


def _to_team_read(team: Team, active_key_count: int) -> TeamRead:
    return TeamRead(
        id=team.id,
        name=team.name,
        slug=team.slug,
        status=team.status,  # type: ignore[arg-type]
        created_at=team.created_at,
        updated_at=team.updated_at,
        policy=TeamPolicyRead.model_validate(team.policy) if team.policy else None,
        active_key_count=active_key_count,
    )


async def create_team(session: AsyncSession, payload: TeamCreateRequest) -> TeamCreateResponse:
    """Create a team, its default policy, and its initial API key atomically."""
    slug = payload.slug or _slugify(payload.name)

    existing = await session.execute(select(Team.id).where(Team.slug == slug))
    if existing.scalar_one_or_none() is not None:
        raise TeamConflictError(f"A team with slug '{slug}' already exists.")

    team = Team(
        name=payload.name,
        slug=slug,
        status="active",
    )
    policy = TeamPolicy(
        team=team,
        routing_policy=payload.routing_policy,
        default_provider=payload.default_provider,
        rpm_limit=payload.rpm_limit,
        budget_inr=payload.budget_inr,
        blocked_topics=payload.blocked_topics,
    )

    generated = generate_api_key()
    api_key = ApiKey(
        team=team,
        name=payload.initial_key_name.strip(),
        key_prefix=generated.key_prefix,
        key_hash=generated.key_hash,
        is_active=True,
    )

    session.add_all([team, policy, api_key])
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise TeamConflictError(f"A team with slug '{slug}' already exists.") from exc

    await session.refresh(team)
    await session.refresh(policy)
    await session.refresh(api_key)

    return TeamCreateResponse(
        id=team.id,
        name=team.name,
        slug=team.slug,
        status=team.status,  # type: ignore[arg-type]
        created_at=team.created_at,
        updated_at=team.updated_at,
        policy=TeamPolicyRead.model_validate(policy),
        active_key_count=1,
        initial_api_key=InitialApiKeySummary(
            id=api_key.id,
            name=api_key.name,
            key_prefix=api_key.key_prefix,
            api_key=generated.raw_key,
            created_at=api_key.created_at,
        ),
    )


async def list_teams(session: AsyncSession) -> list[TeamRead]:
    """List all teams with policy metadata and active API key counts."""
    counts_subquery = (
        select(ApiKey.team_id, func.count(ApiKey.id).label("active_count"))
        .where(ApiKey.is_active.is_(True))
        .group_by(ApiKey.team_id)
        .subquery()
    )
    stmt = (
        select(Team, func.coalesce(counts_subquery.c.active_count, 0))
        .options(selectinload(Team.policy))
        .outerjoin(counts_subquery, Team.id == counts_subquery.c.team_id)
        .order_by(Team.created_at.desc())
    )
    result = await session.execute(stmt)
    return [_to_team_read(team, int(active_count)) for team, active_count in result.all()]


async def get_team(session: AsyncSession, team_id: uuid.UUID) -> TeamRead:
    """Fetch a single team by UUID with policy and active key count."""
    stmt = select(Team).options(selectinload(Team.policy)).where(Team.id == team_id)
    team = (await session.execute(stmt)).scalar_one_or_none()
    if team is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    count_stmt = select(func.count(ApiKey.id)).where(
        ApiKey.team_id == team_id, ApiKey.is_active.is_(True)
    )
    active_count = int((await session.execute(count_stmt)).scalar_one())
    return _to_team_read(team, active_count)
