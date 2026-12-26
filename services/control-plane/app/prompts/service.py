"""Business logic for immutable versioned prompts, promotion, and rollback (M6)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Prompt, PromptVersion, Team
from app.prompts.schemas import (
    PromptCreateRequest,
    PromptDetailRead,
    PromptRead,
    PromptVersionCreateRequest,
    PromptVersionRead,
)
from app.teams.service import TeamNotFoundError

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


class PromptConflictError(Exception):
    """Raised when a prompt name already exists inside a team."""


class PromptNotFoundError(Exception):
    """Raised when a prompt or version is not found for a team."""


def extract_template_variables(template: str) -> list[str]:
    """Return sorted unique {{variable}} names declared in a prompt template."""
    return sorted({match.group(1) for match in _VAR_RE.finditer(template)})


def _resolve_variables(
    template: str,
    required_override: list[str] | None,
    optional_vars: list[str],
) -> tuple[list[str], list[str]]:
    detected = set(extract_template_variables(template))
    opt = sorted({v.strip() for v in optional_vars if v.strip()})
    if required_override is None:
        req = sorted(detected - set(opt))
    else:
        req = sorted({v.strip() for v in required_override if v.strip()})
    return req, opt


async def _ensure_team(session: AsyncSession, team_id: uuid.UUID) -> None:
    if (await session.execute(select(Team.id).where(Team.id == team_id))).scalar_one_or_none() is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")


def _to_prompt_read(prompt: Prompt, versions: list[PromptVersion]) -> PromptRead:
    promoted_num = next(
        (v.version_number for v in versions if v.id == prompt.promoted_version_id),
        None,
    )
    latest_num = max((v.version_number for v in versions), default=0)
    return PromptRead(
        id=prompt.id,
        team_id=prompt.team_id,
        name=prompt.name,
        description=prompt.description,
        tags=list(prompt.tags or []),
        promoted_version_id=prompt.promoted_version_id,
        promoted_version_number=promoted_num,
        latest_version_number=latest_num,
        version_count=len(versions),
        created_at=prompt.created_at,
        updated_at=prompt.updated_at,
    )


async def create_prompt(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: PromptCreateRequest,
) -> PromptDetailRead:
    await _ensure_team(session, team_id)

    req_vars, opt_vars = _resolve_variables(
        payload.template, payload.required_variables, payload.optional_variables
    )
    prompt = Prompt(
        id=uuid.uuid4(),
        team_id=team_id,
        name=payload.name,
        description=payload.description.strip(),
        tags=[t.strip() for t in payload.tags if t.strip()],
    )
    v1 = PromptVersion(
        id=uuid.uuid4(),
        prompt_id=prompt.id,
        team_id=team_id,
        version_number=1,
        template=payload.template,
        required_variables=req_vars,
        optional_variables=opt_vars,
        default_values=dict(payload.default_values or {}),
        status="draft",
        commit_message=payload.commit_message.strip() or "Initial version",
    )
    session.add_all([prompt, v1])
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise PromptConflictError(
            f"Prompt '{payload.name}' already exists for this team."
        ) from exc

    await session.refresh(prompt)
    await session.refresh(v1)
    base = _to_prompt_read(prompt, [v1])
    return PromptDetailRead(**base.model_dump(), versions=[PromptVersionRead.model_validate(v1)])


async def list_prompts(
    session: AsyncSession,
    team_id: uuid.UUID,
    *,
    search: str | None = None,
    tag: str | None = None,
) -> list[PromptRead]:
    await _ensure_team(session, team_id)
    stmt = select(Prompt).where(Prompt.team_id == team_id).order_by(Prompt.updated_at.desc())
    prompts = (await session.execute(stmt)).scalars().all()

    results: list[PromptRead] = []
    search_low = search.strip().lower() if search else None
    tag_low = tag.strip().lower() if tag else None

    for prompt in prompts:
        if search_low and search_low not in prompt.name.lower() and search_low not in prompt.description.lower():
            continue
        if tag_low and tag_low not in [t.lower() for t in (prompt.tags or [])]:
            continue
        versions = (
            await session.execute(
                select(PromptVersion).where(
                    PromptVersion.prompt_id == prompt.id,
                    PromptVersion.team_id == team_id,
                )
            )
        ).scalars().all()
        results.append(_to_prompt_read(prompt, versions))
    return results


async def get_prompt_detail(
    session: AsyncSession,
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
) -> PromptDetailRead:
    prompt = (
        await session.execute(
            select(Prompt).where(Prompt.id == prompt_id, Prompt.team_id == team_id)
        )
    ).scalar_one_or_none()
    if prompt is None:
        raise PromptNotFoundError(f"Prompt '{prompt_id}' not found for this team.")

    versions = (
        await session.execute(
            select(PromptVersion)
            .where(PromptVersion.prompt_id == prompt.id, PromptVersion.team_id == team_id)
            .order_by(PromptVersion.version_number.desc())
        )
    ).scalars().all()
    base = _to_prompt_read(prompt, versions)
    return PromptDetailRead(
        **base.model_dump(),
        versions=[PromptVersionRead.model_validate(v) for v in versions],
    )


async def create_prompt_version(
    session: AsyncSession,
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    payload: PromptVersionCreateRequest,
) -> PromptVersionRead:
    """Always creates a brand-new immutable version; never edits existing versions in place."""
    prompt = (
        await session.execute(
            select(Prompt).where(Prompt.id == prompt_id, Prompt.team_id == team_id)
        )
    ).scalar_one_or_none()
    if prompt is None:
        raise PromptNotFoundError(f"Prompt '{prompt_id}' not found for this team.")

    max_ver = int(
        (
            await session.execute(
                select(func.coalesce(func.max(PromptVersion.version_number), 0)).where(
                    PromptVersion.prompt_id == prompt.id
                )
            )
        ).scalar_one()
    )
    req_vars, opt_vars = _resolve_variables(
        payload.template, payload.required_variables, payload.optional_variables
    )
    version = PromptVersion(
        id=uuid.uuid4(),
        prompt_id=prompt.id,
        team_id=team_id,
        version_number=max_ver + 1,
        template=payload.template,
        required_variables=req_vars,
        optional_variables=opt_vars,
        default_values=dict(payload.default_values or {}),
        status="draft",
        commit_message=payload.commit_message.strip(),
    )
    prompt.updated_at = datetime.now(timezone.utc)
    session.add(version)
    await session.commit()
    await session.refresh(version)
    return PromptVersionRead.model_validate(version)


async def list_prompt_versions(
    session: AsyncSession,
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
) -> list[PromptVersionRead]:
    detail = await get_prompt_detail(session, team_id, prompt_id)
    return detail.versions


async def get_prompt_version(
    session: AsyncSession,
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    version_number: int,
) -> PromptVersionRead:
    pv = (
        await session.execute(
            select(PromptVersion).where(
                PromptVersion.prompt_id == prompt_id,
                PromptVersion.team_id == team_id,
                PromptVersion.version_number == version_number,
            )
        )
    ).scalar_one_or_none()
    if pv is None:
        raise PromptNotFoundError(f"Prompt version {version_number} not found.")
    return PromptVersionRead.model_validate(pv)


async def promote_prompt_version(
    session: AsyncSession,
    team_id: uuid.UUID,
    prompt_id: uuid.UUID,
    version_number: int,
    *,
    promoted_by: str | None = None,
) -> PromptDetailRead:
    """Promote (or roll back to) an immutable version atomically without restart."""
    prompt = (
        await session.execute(
            select(Prompt).where(Prompt.id == prompt_id, Prompt.team_id == team_id)
        )
    ).scalar_one_or_none()
    if prompt is None:
        raise PromptNotFoundError(f"Prompt '{prompt_id}' not found for this team.")

    target = (
        await session.execute(
            select(PromptVersion).where(
                PromptVersion.prompt_id == prompt.id,
                PromptVersion.team_id == team_id,
                PromptVersion.version_number == version_number,
            )
        )
    ).scalar_one_or_none()
    if target is None:
        raise PromptNotFoundError(f"Prompt version {version_number} not found.")

    now = datetime.now(timezone.utc)
    existing_versions = (
        await session.execute(
            select(PromptVersion).where(
                PromptVersion.prompt_id == prompt.id,
                PromptVersion.team_id == team_id,
            )
        )
    ).scalars().all()
    for ver in existing_versions:
        if ver.id == target.id:
            ver.status = "promoted"
            ver.promoted_at = now
            ver.promoted_by = (promoted_by or "control-plane")[:120]
        elif ver.status == "promoted":
            ver.status = "archived"

    prompt.promoted_version_id = target.id
    prompt.updated_at = now
    await session.commit()
    return await get_prompt_detail(session, team_id, prompt_id)
