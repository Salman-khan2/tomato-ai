"""Business logic for issuing, listing, and revoking team API keys."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_keys.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyLimitUpdateRequest,
    ApiKeyMetadata,
)
from app.core.models import ApiKey, Team
from app.core.security import generate_api_key
from app.teams.service import TeamNotFoundError


class ApiKeyNotFoundError(Exception):
    """Raised when an API key ID does not exist for a given team."""


async def _ensure_team_exists(session: AsyncSession, team_id: uuid.UUID) -> None:
    stmt = select(Team.id).where(Team.id == team_id)
    if (await session.execute(stmt)).scalar_one_or_none() is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")


async def create_team_api_key(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: ApiKeyCreateRequest,
) -> ApiKeyCreatedResponse:
    """Generate a secure API key, store only its SHA-256 hash, and return raw key once."""
    await _ensure_team_exists(session, team_id)

    generated = generate_api_key()
    api_key = ApiKey(
        team_id=team_id,
        name=payload.name,
        key_prefix=generated.key_prefix,
        key_hash=generated.key_hash,
        is_active=True,
        rpm_limit=payload.rpm_limit,
    )
    session.add(api_key)
    await session.commit()
    await session.refresh(api_key)

    return ApiKeyCreatedResponse(
        id=api_key.id,
        team_id=api_key.team_id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        is_active=api_key.is_active,
        rpm_limit=api_key.rpm_limit,
        created_at=api_key.created_at,
        last_used_at=api_key.last_used_at,
        api_key=generated.raw_key,
    )


async def list_team_api_keys(
    session: AsyncSession,
    team_id: uuid.UUID,
) -> list[ApiKeyMetadata]:
    """List metadata only (never key hashes or plaintext keys) for a team's API keys."""
    await _ensure_team_exists(session, team_id)

    stmt = (
        select(ApiKey)
        .where(ApiKey.team_id == team_id)
        .order_by(ApiKey.created_at.desc())
    )
    keys = (await session.execute(stmt)).scalars().all()
    return [ApiKeyMetadata.model_validate(key) for key in keys]


async def revoke_team_api_key(
    session: AsyncSession,
    team_id: uuid.UUID,
    key_id: uuid.UUID,
) -> ApiKeyMetadata:
    """Deactivate (revoke) an API key belonging to the specified team."""
    stmt = select(ApiKey).where(ApiKey.id == key_id, ApiKey.team_id == team_id)
    api_key = (await session.execute(stmt)).scalar_one_or_none()
    if api_key is None:
        raise ApiKeyNotFoundError(f"API key '{key_id}' not found for team '{team_id}'.")

    api_key.is_active = False
    await session.commit()
    await session.refresh(api_key)
    return ApiKeyMetadata.model_validate(api_key)


async def update_team_api_key_limit(
    session: AsyncSession,
    team_id: uuid.UUID,
    key_id: uuid.UUID,
    payload: ApiKeyLimitUpdateRequest,
) -> ApiKeyMetadata:
    """Update or clear the per-API-key RPM limit override."""
    stmt = select(ApiKey).where(ApiKey.id == key_id, ApiKey.team_id == team_id)
    api_key = (await session.execute(stmt)).scalar_one_or_none()
    if api_key is None:
        raise ApiKeyNotFoundError(f"API key '{key_id}' not found for team '{team_id}'.")

    api_key.rpm_limit = payload.rpm_limit
    await session.commit()
    await session.refresh(api_key)
    return ApiKeyMetadata.model_validate(api_key)
