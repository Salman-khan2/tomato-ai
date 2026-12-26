"""HTTP routes for the team-isolated versioned Prompt Registry (M6)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.prompts.schemas import (
    PromptCreateRequest,
    PromptDetailRead,
    PromptPromoteRequest,
    PromptRead,
    PromptVersionCreateRequest,
    PromptVersionRead,
)
from app.prompts.service import (
    PromptConflictError,
    PromptNotFoundError,
    create_prompt,
    create_prompt_version,
    get_prompt_detail,
    get_prompt_version,
    list_prompt_versions,
    list_prompts,
    promote_prompt_version,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams/{team_id}/prompts", tags=["Prompts"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.post("", response_model=PromptDetailRead, status_code=status.HTTP_201_CREATED)
async def create_prompt_endpoint(
    team_id: uuid.UUID,
    payload: PromptCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> PromptDetailRead:
    try:
        return await create_prompt(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PromptConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("", response_model=list[PromptRead])
async def list_prompts_endpoint(
    team_id: uuid.UUID,
    search: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> list[PromptRead]:
    try:
        return await list_prompts(session, team_id, search=search, tag=tag)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{prompt_id}", response_model=PromptDetailRead)
async def get_prompt_endpoint(
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> PromptDetailRead:
    try:
        return await get_prompt_detail(session, team_id, prompt_id)
    except PromptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/{prompt_id}/versions",
    response_model=PromptVersionRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_prompt_version_endpoint(
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    payload: PromptVersionCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> PromptVersionRead:
    try:
        return await create_prompt_version(session, team_id, prompt_id, payload)
    except PromptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{prompt_id}/versions", response_model=list[PromptVersionRead])
async def list_prompt_versions_endpoint(
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> list[PromptVersionRead]:
    try:
        return await list_prompt_versions(session, team_id, prompt_id)
    except PromptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{prompt_id}/versions/{version_number}", response_model=PromptVersionRead)
async def get_prompt_version_endpoint(
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    version_number: int,
    session: AsyncSession = Depends(get_db_session),
) -> PromptVersionRead:
    try:
        return await get_prompt_version(session, team_id, prompt_id, version_number)
    except PromptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{prompt_id}/versions/{version_number}/promote", response_model=PromptDetailRead)
async def promote_prompt_version_endpoint(
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    version_number: int,
    payload: PromptPromoteRequest | None = None,
    x_tomato_actor: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> PromptDetailRead:
    """Promote (or roll back to) a historical immutable version without restarting services."""
    actor = (payload.promoted_by if payload and payload.promoted_by else None) or x_tomato_actor
    try:
        return await promote_prompt_version(
            session, team_id, prompt_id, version_number, promoted_by=actor
        )
    except PromptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
