"""HTTP routes for team guardrails configuration and operational status (M5)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.guardrails.schemas import GuardrailConfigUpdateRequest, TeamGuardrailSummary
from app.guardrails.service import (
    get_team_guardrails,
    list_guardrail_summaries,
    update_team_guardrails,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams", tags=["Guardrails"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.get("/guardrails/summary", response_model=list[TeamGuardrailSummary])
async def list_guardrail_summaries_endpoint(
    session: AsyncSession = Depends(get_db_session),
) -> list[TeamGuardrailSummary]:
    return await list_guardrail_summaries(session)


@router.get("/{team_id}/guardrails", response_model=TeamGuardrailSummary)
async def get_team_guardrails_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> TeamGuardrailSummary:
    try:
        return await get_team_guardrails(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{team_id}/guardrails", response_model=TeamGuardrailSummary)
async def update_team_guardrails_endpoint(
    team_id: uuid.UUID,
    payload: GuardrailConfigUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamGuardrailSummary:
    try:
        return await update_team_guardrails(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
