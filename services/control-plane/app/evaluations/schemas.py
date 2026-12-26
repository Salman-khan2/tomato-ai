"""Pydantic v2 schemas for evaluation datasets, runs, cases, and comparisons (M6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DatasetCaseInput(BaseModel):
    input_messages: list[dict[str, Any]] = Field(..., min_length=1)
    variables: dict[str, Any] = Field(default_factory=dict)
    expected_answer: str | None = None
    expected_properties: dict[str, Any] | None = None
    rubric: str | None = None
    category: str | None = Field(default=None, max_length=60)
    tags: list[str] = Field(default_factory=list)


class DatasetCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)
    category: str = Field(default="general", max_length=60)
    tags: list[str] = Field(default_factory=list)
    cases: list[DatasetCaseInput] = Field(..., min_length=1)


class DatasetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    category: str | None = Field(default=None, max_length=60)
    tags: list[str] | None = None
    cases: list[DatasetCaseInput] | None = Field(default=None, min_length=1)


class DatasetCaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_index: int
    input_messages: list[dict[str, Any]]
    variables: dict[str, Any]
    expected_answer: str | None = None
    expected_properties: dict[str, Any] | None = None
    rubric: str | None = None
    category: str | None = None
    tags: list[str]


class DatasetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    description: str
    category: str
    tags: list[str]
    version: int
    case_count: int = 0
    created_at: datetime
    updated_at: datetime


class DatasetDetailRead(DatasetRead):
    cases: list[DatasetCaseRead] = Field(default_factory=list)


class EvalRunCreateRequest(BaseModel):
    dataset_id: uuid.UUID
    prompt_version_ids: list[uuid.UUID] = Field(default_factory=list)
    models: list[str] = Field(..., min_length=2)
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("models")
    @classmethod
    def _clean_models(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(v.strip() for v in values if v and v.strip()))
        if len(cleaned) < 2:
            raise ValueError("At least two distinct models must be selected for comparison.")
        return cleaned


class EvalCombinationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    prompt_version_id: uuid.UUID | None
    prompt_label: str
    model: str
    provider: str | None
    scoring_method: str
    judge_model: str | None
    accuracy_score: float | None
    passed_cases: int
    failed_cases: int
    error_cases: int
    avg_latency_ms: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    input_tokens: int
    output_tokens: int
    total_tokens: int
    usage_source: str
    estimated_cost_inr: Decimal | None
    pricing_status: str


class EvalCaseResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    combination_id: uuid.UUID
    case_index: int
    status: str
    score: float | None
    scoring_method: str
    rubric: str | None
    judge_model: str | None
    latency_ms: float | None
    input_tokens: int
    output_tokens: int
    total_tokens: int
    usage_source: str
    cost_inr: Decimal | None
    pricing_status: str
    response_preview: str | None
    details: dict[str, Any]
    error_message: str | None
    request_id: str | None


class EvalRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    team_id: uuid.UUID
    dataset_id: uuid.UUID | None
    dataset_name: str
    dataset_version: int
    prompt_version_ids: list[str]
    models: list[str]
    status: str
    cancel_requested: bool
    total_tasks: int
    completed_tasks: int
    failed_tasks: int
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class EvalRunDetailRead(EvalRunRead):
    combinations: list[EvalCombinationRead] = Field(default_factory=list)


class EvalCompareResponse(BaseModel):
    run_id: uuid.UUID
    dataset_name: str
    dataset_version: int
    combinations: list[EvalCombinationRead]
    tradeoff_summary: list[str]
