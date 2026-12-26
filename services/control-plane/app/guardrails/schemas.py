"""Pydantic v2 schemas for team guardrails configuration and safe audit events (M5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GuardrailConfigUpdateRequest(BaseModel):
    pii_redaction_enabled: bool | None = None
    pii_restore_placeholders: bool | None = None
    blocked_topics: list[str] | None = None
    prompt_injection_protection_enabled: bool | None = None
    prompt_injection_action: Literal["block", "flag"] | None = None
    json_schema_validation_enabled: bool | None = None
    json_schema_repair_enabled: bool | None = None


class GuardrailEventRead(BaseModel):
    """Non-sensitive guardrail event metadata (never contains raw prompts or PII)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    request_id: str
    stage: str
    rule_type: str
    action: str
    detail: str
    created_at: datetime


class TeamGuardrailSummary(BaseModel):
    team_id: uuid.UUID
    team_name: str
    team_slug: str
    pii_redaction_enabled: bool
    pii_restore_placeholders: bool
    blocked_topics: list[str]
    prompt_injection_protection_enabled: bool
    prompt_injection_action: str
    json_schema_validation_enabled: bool
    json_schema_repair_enabled: bool
    total_events: int
    blocked_count: int
    redacted_count: int
    flagged_count: int
    repaired_count: int
    recent_events: list[GuardrailEventRead] = Field(default_factory=list)
