"""HTTP routes for team budgets and usage reporting (M3)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.budgets.schemas import TeamBudgetRead, TeamBudgetUpdateRequest, UsageRecordRead
from app.budgets.service import (
    get_team_budget,
    list_team_budgets,
    list_team_usage,
    update_team_budget,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams", tags=["Budgets & Usage"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.get("/budgets/summary", response_model=list[TeamBudgetRead])
async def list_budgets_summary_endpoint(
    session: AsyncSession = Depends(get_db_session),
) -> list[TeamBudgetRead]:
    """Return real-time budget and usage summary for every product team."""
    return await list_team_budgets(session)


@router.get("/{team_id}/budget", response_model=TeamBudgetRead)
async def get_team_budget_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> TeamBudgetRead:
    """Retrieve a team's configured budgets, current usage, and active reservations."""
    try:
        return await get_team_budget(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{team_id}/budget", response_model=TeamBudgetRead)
async def update_team_budget_endpoint(
    team_id: uuid.UUID,
    payload: TeamBudgetUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamBudgetRead:
    """Create or update a team's monthly token budget, monthly INR budget, or daily INR limit."""
    try:
        return await update_team_budget(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{team_id}/usage", response_model=list[UsageRecordRead])
async def list_team_usage_endpoint(
    team_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> list[UsageRecordRead]:
    """List usage records for a single team (strictly isolated)."""
    try:
        return await list_team_usage(session, team_id, limit=limit, offset=offset)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
