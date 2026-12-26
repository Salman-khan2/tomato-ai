"""Pydantic v2 schemas for team semantic cache configuration, metrics, and invalidation (M4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class CacheConfigUpdateRequest(BaseModel):
    cache_enabled: bool | None = None
    cache_similarity_threshold: float | None = Field(default=None, ge=0.5, le=1.0)
    cache_ttl_seconds: int | None = Field(default=None, gt=0, le=604800)


class TeamCacheSummary(BaseModel):
    team_id: uuid.UUID
    team_name: str
    team_slug: str
    cache_enabled: bool
    cache_similarity_threshold: float
    cache_ttl_seconds: int | None
    active_entries: int
    total_lookups: int
    total_hits: int
    total_misses: int
    total_errors: int
    hit_rate_percent: float
    avg_embedding_latency_ms: float | None
    avg_search_latency_ms: float | None
    avg_store_latency_ms: float | None
    estimated_calls_avoided: int
    estimated_savings_inr: Decimal


class CacheEntryMetadata(BaseModel):
    """Safe metadata for a cached entry (never exposes raw prompt text or embeddings)."""

    id: uuid.UUID
    team_id: uuid.UUID
    model: str
    embedding_model: str
    embedding_dim: int
    prompt_version: str | None
    hit_count: int
    cache_metadata: dict
    created_at: datetime
    expires_at: datetime


class CacheInvalidationResponse(BaseModel):
    deleted_count: int
