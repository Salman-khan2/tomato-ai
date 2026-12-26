"""Pydantic v2 schemas for the versioned Prompt Registry (M6)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROMPT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,119}$")


class PromptVersionCreateRequest(BaseModel):
    template: str = Field(..., min_length=1, max_length=32000)
    required_variables: list[str] | None = None
    optional_variables: list[str] = Field(default_factory=list)
    default_values: dict[str, Any] = Field(default_factory=dict)
    commit_message: str = Field(default="", max_length=240)


class PromptCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)
    tags: list[str] = Field(default_factory=list)
    template: str = Field(..., min_length=1, max_length=32000)
    required_variables: list[str] | None = None
    optional_variables: list[str] = Field(default_factory=list)
    default_values: dict[str, Any] = Field(default_factory=dict)
    commit_message: str = Field(default="Initial version", max_length=240)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not PROMPT_NAME_RE.match(normalized):
            raise ValueError(
                "Prompt name must be 2–120 chars using lowercase letters, numbers, '.', '_', or '-'."
            )
        return normalized


class PromptVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    prompt_id: uuid.UUID
    team_id: uuid.UUID
    version_number: int
    template: str
    required_variables: list[str]
    optional_variables: list[str]
    default_values: dict[str, Any]
    status: str
    commit_message: str
    promoted_at: datetime | None = None
    promoted_by: str | None = None
    created_at: datetime


class PromptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    description: str
    tags: list[str]
    promoted_version_id: uuid.UUID | None = None
    promoted_version_number: int | None = None
    latest_version_number: int = 0
    version_count: int = 0
    created_at: datetime
    updated_at: datetime


class PromptDetailRead(PromptRead):
    versions: list[PromptVersionRead] = Field(default_factory=list)


class PromptPromoteRequest(BaseModel):
    promoted_by: str | None = Field(default=None, max_length=120)
