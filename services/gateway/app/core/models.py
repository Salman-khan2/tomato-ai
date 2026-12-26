"""SQLAlchemy 2.x async ORM models matching Alembic migrations 0001–0003."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import UserDefinedType


class _PGVector(UserDefinedType):
    """Lightweight pgvector SQLAlchemy type supporting vector literals."""

    cache_ok = True

    def get_col_spec(self, **_kw) -> str:
        return "vector"


class Base(DeclarativeBase):
    """Declarative base for Gateway ORM models."""


_JSON_VARIANT = JSON().with_variant(JSONB(astext_type=String()), "postgresql")
_VECTOR_VARIANT = JSON().with_variant(_PGVector(), "postgresql")


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'inactive', 'suspended')", name="ck_teams_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    policy: Mapped[TeamPolicy | None] = relationship(
        "TeamPolicy", back_populates="team", uselist=False, lazy="selectin"
    )
    api_keys: Mapped[list[ApiKey]] = relationship("ApiKey", back_populates="team", lazy="select")


class TeamPolicy(Base):
    __tablename__ = "team_policies"
    __table_args__ = (
        CheckConstraint(
            "default_provider IN ('openai', 'gemini')",
            name="ck_team_policies_default_provider",
        ),
        CheckConstraint("rpm_limit > 0", name="ck_team_policies_rpm_limit_positive"),
        CheckConstraint("budget_inr >= 0", name="ck_team_policies_budget_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("teams.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    routing_policy: Mapped[str] = mapped_column(
        String(50), nullable=False, default="default", server_default="default"
    )
    default_provider: Mapped[str] = mapped_column(
        String(30), nullable=False, default="openai", server_default="openai"
    )
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=60, server_default="60")
    budget_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    monthly_token_budget: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    daily_spend_limit_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    cache_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    cache_similarity_threshold: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.92, server_default="0.92"
    )
    cache_ttl_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pii_redaction_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    pii_restore_placeholders: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    prompt_injection_protection_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    prompt_injection_action: Mapped[str] = mapped_column(
        String(20), nullable=False, default="block", server_default="block"
    )
    json_schema_validation_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    json_schema_repair_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    blocked_topics: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    team: Mapped[Team] = relationship("Team", back_populates="policy")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("teams.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true", index=True
    )
    rpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    team: Mapped[Team] = relationship("Team", back_populates="api_keys")


class UsageRecord(Base):
    __tablename__ = "usage_records"
    __table_args__ = (
        Index("ix_usage_records_team_month", "team_id", "period_month"),
        Index("ix_usage_records_team_day", "team_id", "period_day"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("api_keys.id", ondelete="SET NULL"), index=True, nullable=True
    )
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    usage_source: Mapped[str] = mapped_column(String(20), nullable=False)
    cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 6), nullable=False, default=Decimal("0.000000"), server_default="0.000000"
    )
    pricing_status: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    period_month: Mapped[str] = mapped_column(String(7), index=True, nullable=False)
    period_day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BudgetReservation(Base):
    __tablename__ = "budget_reservations"
    __table_args__ = (
        Index("ix_budget_reservations_team_status_month", "team_id", "status", "period_month"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True
    )
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    reserved_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 6), nullable=False, default=Decimal("0.000000"), server_default="0.000000"
    )
    actual_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    actual_inr: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active", index=True
    )
    period_month: Mapped[str] = mapped_column(String(7), nullable=False)
    period_day: Mapped[str] = mapped_column(String(10), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class SemanticCacheEntry(Base):
    __tablename__ = "semantic_cache_entries"
    __table_args__ = (
        Index("ix_semantic_cache_team_model_expires", "team_id", "embedding_model", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    cache_key: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(_VECTOR_VARIANT, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(120), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    generation_config: Mapped[dict] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default="{}"
    )
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cached_response: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    cache_metadata: Mapped[dict] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default="{}"
    )
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)


class CacheMetrics(Base):
    __tablename__ = "cache_metrics"
    __table_args__ = (
        UniqueConstraint("team_id", "period_day", name="uq_cache_metrics_team_day"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    period_day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    lookups: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    hits: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    misses: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    errors: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    embedding_latency_ms_sum: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    search_latency_ms_sum: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    store_latency_ms_sum: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0"
    )
    store_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    estimated_calls_avoided: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    estimated_savings_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 6), nullable=False, default=Decimal("0.000000"), server_default="0.000000"
    )


class GuardrailEvent(Base):
    """Non-sensitive audit record of guardrail actions (never stores raw prompts/PII)."""

    __tablename__ = "guardrail_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    request_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    rule_type: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    detail: Mapped[str] = mapped_column(String(240), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False, server_default=func.now()
    )


class Prompt(Base):
    __tablename__ = "prompts"
    __table_args__ = (UniqueConstraint("team_id", "name", name="uq_prompts_team_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    tags: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False, default=list, server_default="[]")
    promoted_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class PromptVersion(Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("prompt_id", "version_number", name="uq_prompt_versions_num"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    prompt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("prompts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("teams.id", ondelete="CASCADE"), index=True, nullable=False
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    required_variables: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list, server_default="[]"
    )
    optional_variables: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list, server_default="[]"
    )
    default_values: Mapped[dict] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="draft", server_default="draft"
    )
    commit_message: Mapped[str] = mapped_column(
        String(240), nullable=False, default="", server_default=""
    )
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    promoted_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
