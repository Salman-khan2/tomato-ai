"""HTTP routes for team management."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.teams.schemas import TeamCreateRequest, TeamCreateResponse, TeamRead
from app.teams.service import (
    TeamConflictError,
    TeamNotFoundError,
    create_team,
    get_team,
    list_teams,
)

router = APIRouter(prefix="/api/teams", tags=["Teams"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.post("", response_model=TeamCreateResponse, status_code=status.HTTP_201_CREATED)
async def create_team_endpoint(
    payload: TeamCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamCreateResponse:
    """Create a new product team, default policy, and one-time initial API key."""
    try:
        return await create_team(session, payload)
    except TeamConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("", response_model=list[TeamRead])
async def list_teams_endpoint(
    session: AsyncSession = Depends(get_db_session),
) -> list[TeamRead]:
    """List all registered teams and their policy metadata."""
    return await list_teams(session)


@router.get("/{team_id}", response_model=TeamRead)
async def get_team_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> TeamRead:
    """Fetch details for a specific team."""
    try:
        return await get_team(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
