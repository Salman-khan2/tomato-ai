"""Pydantic v2 schemas for API key management (hashes are never exposed)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    rpm_limit: int | None = Field(default=None, gt=0, le=100000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("API key name must not be blank.")
        return stripped


class ApiKeyLimitUpdateRequest(BaseModel):
    rpm_limit: int | None = Field(default=None, gt=0, le=100000)


class ApiKeyMetadata(BaseModel):
    """Public metadata for an API key. Never contains plaintext key or key_hash."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    key_prefix: str
    is_active: bool
    rpm_limit: int | None = None
    created_at: datetime
    last_used_at: datetime | None = None


class ApiKeyCreatedResponse(ApiKeyMetadata):
    """Returned ONCE when a new API key is generated."""

    api_key: str
