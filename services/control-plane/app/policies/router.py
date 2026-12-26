"""HTTP routes for team routing policy management (M2)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.policies.schemas import TeamPolicyUpdateRequest
from app.policies.service import get_team_policy, update_team_policy
from app.teams.schemas import TeamPolicyRead
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams/{team_id}/policy", tags=["Policies"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.get("", response_model=TeamPolicyRead)
async def get_policy_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> TeamPolicyRead:
    """Read a team's routing policy."""
    try:
        return await get_team_policy(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("", response_model=TeamPolicyRead)
async def update_policy_endpoint(
    team_id: uuid.UUID,
    payload: TeamPolicyUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamPolicyRead:
    """Update a team's routing policy, default provider, or limits."""
    try:
        return await update_team_policy(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
