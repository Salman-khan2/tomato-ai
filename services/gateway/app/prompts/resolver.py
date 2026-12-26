"""Team-isolated prompt resolution and safe single-pass {{var}} rendering (M6).

Never uses Python ``str.format`` or ``eval`` so untrusted variable values cannot
execute code or cause recursive template expansion.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Prompt, PromptVersion

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


class PromptResolutionError(Exception):
    """Safe client-facing prompt resolution or variable validation error."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "prompt_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class ResolvedPrompt:
    prompt_id: uuid.UUID
    prompt_name: str
    version_id: uuid.UUID
    version_number: int
    rendered_text: str
    cache_version_tag: str


def render_template_safely(
    template: str,
    *,
    required_variables: list[str],
    default_values: dict[str, Any],
    supplied_variables: dict[str, Any],
) -> str:
    """Validate required variables and substitute {{var}} placeholders in one pass."""
    merged: dict[str, str] = {}
    for k, v in (default_values or {}).items():
        if v is not None:
            merged[str(k)] = str(v)
    for k, v in (supplied_variables or {}).items():
        if v is not None:
            merged[str(k)] = str(v)

    missing = [
        var
        for var in required_variables
        if var not in merged or not str(merged[var]).strip()
    ]
    if missing:
        raise PromptResolutionError(
            f"Missing required prompt variable(s): {', '.join(missing)}.",
            status_code=400,
            code="missing_prompt_variables",
        )

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        return merged.get(name, match.group(0))

    return _VAR_RE.sub(_sub, template)


async def resolve_team_prompt(
    session: AsyncSession,
    *,
    team_id: uuid.UUID,
    prompt_ref: dict[str, Any] | None,
    header_prompt_name: str | None = None,
    header_prompt_version: str | None = None,
) -> ResolvedPrompt | None:
    """Resolve a registered prompt strictly scoped to ``team_id``."""
    name: str | None = None
    version_num: int | None = None
    variables: dict[str, Any] = {}

    if isinstance(prompt_ref, dict):
        raw_name = prompt_ref.get("name") or prompt_ref.get("id")
        if raw_name:
            name = str(raw_name).strip()
        if prompt_ref.get("version") is not None:
            try:
                version_num = int(prompt_ref["version"])
            except (ValueError, TypeError) as exc:
                raise PromptResolutionError(
                    "Prompt version must be a positive integer.",
                    status_code=400,
                    code="invalid_prompt_version",
                ) from exc
        if isinstance(prompt_ref.get("variables"), dict):
            variables = prompt_ref["variables"]
    elif header_prompt_name and header_prompt_name.strip():
        name = header_prompt_name.strip()
        if header_prompt_version and header_prompt_version.strip():
            try:
                version_num = int(header_prompt_version.strip())
            except ValueError as exc:
                raise PromptResolutionError(
                    "X-Tomato-Prompt-Version must be a positive integer when referencing a prompt.",
                    status_code=400,
                    code="invalid_prompt_version",
                ) from exc

    if not name:
        return None

    # Allow lookup by UUID or prompt name, strictly within the authenticated team.
    prompt: Prompt | None = None
    try:
        prompt_uuid = uuid.UUID(name)
        prompt = (
            await session.execute(
                select(Prompt).where(Prompt.id == prompt_uuid, Prompt.team_id == team_id)
            )
        ).scalar_one_or_none()
    except ValueError:
        prompt = (
            await session.execute(
                select(Prompt).where(Prompt.name == name, Prompt.team_id == team_id)
            )
        ).scalar_one_or_none()

    if prompt is None:
        raise PromptResolutionError(
            f"Prompt '{name}' was not found for this team.",
            status_code=404,
            code="prompt_not_found",
        )

    pv: PromptVersion | None = None
    if version_num is not None:
        if version_num < 1:
            raise PromptResolutionError(
                "Prompt version must be >= 1.",
                status_code=400,
                code="invalid_prompt_version",
            )
        pv = (
            await session.execute(
                select(PromptVersion).where(
                    PromptVersion.prompt_id == prompt.id,
                    PromptVersion.team_id == team_id,
                    PromptVersion.version_number == version_num,
                )
            )
        ).scalar_one_or_none()
        if pv is None:
            raise PromptResolutionError(
                f"Prompt '{prompt.name}' version {version_num} not found.",
                status_code=404,
                code="prompt_version_not_found",
            )
    else:
        if prompt.promoted_version_id is None:
            raise PromptResolutionError(
                f"Prompt '{prompt.name}' has no promoted production version.",
                status_code=409,
                code="no_promoted_version",
            )
        pv = (
            await session.execute(
                select(PromptVersion).where(
                    PromptVersion.id == prompt.promoted_version_id,
                    PromptVersion.prompt_id == prompt.id,
                    PromptVersion.team_id == team_id,
                )
            )
        ).scalar_one_or_none()
        if pv is None:
            raise PromptResolutionError(
                f"Promoted version for prompt '{prompt.name}' is unavailable.",
                status_code=409,
                code="no_promoted_version",
            )

    rendered = render_template_safely(
        pv.template,
        required_variables=list(pv.required_variables or []),
        default_values=dict(pv.default_values or {}),
        supplied_variables=variables,
    )
    return ResolvedPrompt(
        prompt_id=prompt.id,
        prompt_name=prompt.name,
        version_id=pv.id,
        version_number=pv.version_number,
        rendered_text=rendered,
        cache_version_tag=f"{prompt.id}:v{pv.version_number}",
    )
