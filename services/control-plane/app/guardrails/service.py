"""Business logic for team guardrail configuration and non-sensitive event summaries (M5)."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.models import GuardrailEvent, Team, TeamPolicy
from app.guardrails.schemas import (
    GuardrailConfigUpdateRequest,
    GuardrailEventRead,
    TeamGuardrailSummary,
)
from app.teams.service import TeamNotFoundError


async def _build_summary(
    session: AsyncSession,
    team: Team,
    *,
    include_events: bool = False,
) -> TeamGuardrailSummary:
    policy = team.policy
    action_rows = (
        await session.execute(
            select(GuardrailEvent.action, func.count(GuardrailEvent.id))
            .where(GuardrailEvent.team_id == team.id)
            .group_by(GuardrailEvent.action)
        )
    ).all()
    counts = {str(action): int(cnt) for action, cnt in action_rows}
    recent: list[GuardrailEventRead] = []
    if include_events:
        ev_rows = (
            await session.execute(
                select(GuardrailEvent)
                .where(GuardrailEvent.team_id == team.id)
                .order_by(GuardrailEvent.created_at.desc())
                .limit(25)
            )
        ).scalars().all()
        recent = [GuardrailEventRead.model_validate(ev) for ev in ev_rows]

    return TeamGuardrailSummary(
        team_id=team.id,
        team_name=team.name,
        team_slug=team.slug,
        pii_redaction_enabled=bool(policy.pii_redaction_enabled) if policy else True,
        pii_restore_placeholders=bool(policy.pii_restore_placeholders) if policy else False,
        blocked_topics=list(policy.blocked_topics or []) if policy else [],
        prompt_injection_protection_enabled=(
            bool(policy.prompt_injection_protection_enabled) if policy else True
        ),
        prompt_injection_action=str(policy.prompt_injection_action or "block") if policy else "block",
        json_schema_validation_enabled=(
            bool(policy.json_schema_validation_enabled) if policy else True
        ),
        json_schema_repair_enabled=bool(policy.json_schema_repair_enabled) if policy else True,
        total_events=sum(counts.values()),
        blocked_count=counts.get("blocked", 0),
        redacted_count=counts.get("redacted", 0),
        flagged_count=counts.get("flagged", 0),
        repaired_count=counts.get("repaired", 0),
        recent_events=recent,
    )


async def list_guardrail_summaries(session: AsyncSession) -> list[TeamGuardrailSummary]:
    teams = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).order_by(Team.created_at.desc())
        )
    ).scalars().all()
    return [await _build_summary(session, team, include_events=False) for team in teams]


async def get_team_guardrails(session: AsyncSession, team_id: uuid.UUID) -> TeamGuardrailSummary:
    team = (
        await session.execute(
            select(Team).options(selectinload(Team.policy)).where(Team.id == team_id)
        )
    ).scalar_one_or_none()
    if team is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")
    return await _build_summary(session, team, include_events=True)


async def update_team_guardrails(
    session: AsyncSession,
    team_id: uuid.UUID,
    payload: GuardrailConfigUpdateRequest,
) -> TeamGuardrailSummary:
    policy = (
        await session.execute(select(TeamPolicy).where(TeamPolicy.team_id == team_id))
    ).scalar_one_or_none()
    if policy is None:
        raise TeamNotFoundError(f"Team '{team_id}' not found.")

    updates = payload.model_dump(exclude_none=True)
    if "blocked_topics" in updates:
        updates["blocked_topics"] = [
            t.strip() for t in updates["blocked_topics"] if isinstance(t, str) and t.strip()
        ]
    for field_name, value in updates.items():
        setattr(policy, field_name, value)

    await session.commit()
    return await get_team_guardrails(session, team_id)
