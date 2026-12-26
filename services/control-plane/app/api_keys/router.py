"""HTTP routes for team API key management."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_keys.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyLimitUpdateRequest,
    ApiKeyMetadata,
)
from app.api_keys.service import (
    ApiKeyNotFoundError,
    create_team_api_key,
    list_team_api_keys,
    revoke_team_api_key,
    update_team_api_key_limit,
)
from app.teams.service import TeamNotFoundError

router = APIRouter(prefix="/api/teams/{team_id}/keys", tags=["API Keys"])


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


@router.post("", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_key_endpoint(
    team_id: uuid.UUID,
    payload: ApiKeyCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyCreatedResponse:
    """Generate a new API key for a team. The raw key is returned only once."""
    try:
        return await create_team_api_key(session, team_id, payload)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("", response_model=list[ApiKeyMetadata])
async def list_keys_endpoint(
    team_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> list[ApiKeyMetadata]:
    """List API key metadata for a team (never hashes or plaintext keys)."""
    try:
        return await list_team_api_keys(session, team_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{key_id}/revoke", response_model=ApiKeyMetadata)
async def revoke_key_endpoint(
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyMetadata:
    """Revoke an active API key for a team."""
    try:
        return await revoke_team_api_key(session, team_id, key_id)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{key_id}/limit", response_model=ApiKeyMetadata)
async def update_key_limit_endpoint(
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    payload: ApiKeyLimitUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyMetadata:
    """Set or clear the per-API-key requests-per-minute override."""
    try:
        return await update_team_api_key_limit(session, team_id, key_id, payload)
    except ApiKeyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
