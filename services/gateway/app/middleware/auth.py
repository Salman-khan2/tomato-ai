"""Authentication middleware / FastAPI dependencies for team API keys."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.models import ApiKey, Team
from app.core.security import extract_bearer_token, hash_api_key, verify_key_hash
from app.guardrails.engine import TeamGuardrailPolicy

logger = logging.getLogger(__name__)

# Exposes HTTP Bearer Authorize button in Swagger UI while preserving custom 401 JSON errors.
_bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Team API key in format: tmt_<prefix>_<secret>",
)


@dataclass(frozen=True)
class AuthenticatedContext:
    """Validated team and policy context attached to an authenticated request."""

    team_id: uuid.UUID
    team_slug: str
    api_key_id: uuid.UUID
    key_prefix: str
    default_provider: str
    routing_policy: str
    effective_rpm_limit: int = 60
    cache_enabled: bool = True
    cache_similarity_threshold: float = 0.92
    cache_ttl_seconds: int | None = None
    guardrail_policy: TeamGuardrailPolicy | None = None


async def get_db_session(request: Request):
    """Yield an async database session from the application state."""
    db_manager = request.app.state.db
    async for session in db_manager.session():
        yield session


def _auth_error(detail: str, status_code: int = status.HTTP_401_UNAUTHORIZED) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "error": {
                "message": detail,
                "type": "authentication_error",
                "code": "invalid_api_key" if status_code == 401 else "team_inactive",
            }
        },
        headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
    )


async def authenticate_team(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
) -> AuthenticatedContext:
    """Authenticate an incoming request via Authorization: Bearer <api_key>."""
    raw_key = (
        credentials.credentials.strip()
        if credentials is not None and credentials.scheme.lower() == "bearer" and credentials.credentials.strip()
        else extract_bearer_token(request.headers.get("Authorization"))
    )
    if not raw_key:
        raise _auth_error("Missing or malformed Authorization Bearer token.")

    key_hash = hash_api_key(raw_key)
    stmt = (
        select(ApiKey)
        .options(selectinload(ApiKey.team).selectinload(Team.policy))
        .where(ApiKey.key_hash == key_hash)
    )
    result = await session.execute(stmt)
    api_key = result.scalar_one_or_none()

    if api_key is None or not verify_key_hash(raw_key, api_key.key_hash):
        logger.warning("Rejected invalid API key attempt.")
        raise _auth_error("Invalid API key.")

    if not api_key.is_active:
        logger.warning("Rejected revoked/inactive API key prefix=%s.", api_key.key_prefix)
        raise _auth_error("API key has been revoked or deactivated.")

    team = api_key.team
    if team is None or team.status != "active":
        logger.warning(
            "Rejected API key prefix=%s for non-active team status=%s.",
            api_key.key_prefix,
            team.status if team else "missing",
        )
        raise _auth_error("Team is not active.", status_code=status.HTTP_403_FORBIDDEN)

    default_provider = (
        team.policy.default_provider
        if team.policy and team.policy.default_provider
        else request.app.state.settings.default_provider
    )
    routing_policy = team.policy.routing_policy if team.policy else "default"
    effective_rpm = (
        api_key.rpm_limit
        if api_key.rpm_limit is not None
        else (team.policy.rpm_limit if team.policy and team.policy.rpm_limit else 60)
    )
    cache_enabled = bool(team.policy.cache_enabled) if team.policy and team.policy.cache_enabled is not None else True
    cache_threshold = (
        float(team.policy.cache_similarity_threshold)
        if team.policy and team.policy.cache_similarity_threshold is not None
        else request.app.state.settings.cache_default_similarity_threshold
    )
    cache_ttl = team.policy.cache_ttl_seconds if team.policy else None
    guardrail_policy = (
        TeamGuardrailPolicy(
            pii_redaction_enabled=bool(team.policy.pii_redaction_enabled),
            pii_restore_placeholders=bool(team.policy.pii_restore_placeholders),
            blocked_topics=list(team.policy.blocked_topics or []),
            prompt_injection_protection_enabled=bool(team.policy.prompt_injection_protection_enabled),
            prompt_injection_action=str(team.policy.prompt_injection_action or "block"),
            json_schema_validation_enabled=bool(team.policy.json_schema_validation_enabled),
            json_schema_repair_enabled=bool(team.policy.json_schema_repair_enabled),
        )
        if team.policy is not None
        else TeamGuardrailPolicy()
    )

    # Best-effort last_used_at update.
    try:
        api_key.last_used_at = datetime.now(timezone.utc)
        await session.commit()
    except Exception:
        await session.rollback()
        logger.warning("Failed to update last_used_at for key prefix=%s.", api_key.key_prefix)

    return AuthenticatedContext(
        team_id=team.id,
        team_slug=team.slug,
        api_key_id=api_key.id,
        key_prefix=api_key.key_prefix,
        default_provider=default_provider,
        routing_policy=routing_policy,
        effective_rpm_limit=int(effective_rpm),
        cache_enabled=cache_enabled,
        cache_similarity_threshold=cache_threshold,
        cache_ttl_seconds=cache_ttl,
        guardrail_policy=guardrail_policy,
    )
