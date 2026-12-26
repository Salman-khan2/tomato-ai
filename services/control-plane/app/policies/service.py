"""Business logic for reading and updating team routing policies (M2)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Team, TeamPolicy
from app.policies.schemas import TeamPolicyUpdateRequest
from app.teams.schemas import TeamPolicyRead
from app.teams.service import TeamNotFoundError


async def get_team_policy(session: AsyncSession, team_id: uuid.UUID) -> TeamPolicyRead:
    """Return the active policy for the specified team."""
    stmt = select(TeamPolicy).where(TeamPolicy.team_id == team_id)
    policy = (await session.execute(stmt)).scalar_one_or_none()
    if policy is None:
        team_exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
        if team_exists is None:
            raise TeamNotFoundError(f"Team '{team_id}' not found.")
        raise TeamNotFoundError(f"Policy not found for team '{team_id}'.")
    return TeamPolicyRead.model_validate(policy)


async def update_team_policy(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: TeamPolicyUpdateRequest,
) -> TeamPolicyRead:
    """Update routing policy and limits for an existing team."""
    stmt = select(TeamPolicy).where(TeamPolicy.team_id == team_id)
    policy = (await session.execute(stmt)).scalar_one_or_none()
    if policy is None:
        team_exists = (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none()
        if team_exists is None:
            raise TeamNotFoundError(f"Team '{team_id}' not found.")
        raise TeamNotFoundError(f"Policy not found for team '{team_id}'.")

    updates = payload.model_dump(exclude_none=True)
    for field_name, value in updates.items():
        setattr(policy, field_name, value)

    await session.commit()
    await session.refresh(policy)
    return TeamPolicyRead.model_validate(policy)
