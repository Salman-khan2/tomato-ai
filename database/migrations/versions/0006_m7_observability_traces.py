"""M7 Observability: asynchronous request_traces table and analytics indexes.

Revision ID: 0006_m7_observability
Revises: 0005_m6_prompts_and_evals
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_m7_observability"
down_revision: str | None = "0005_m6_prompts_and_evals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "request_traces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("api_key_prefix", sa.String(length=20), nullable=True),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("endpoint", sa.String(length=120), nullable=False, server_default="/v1/chat/completions"),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("request_type", sa.String(length=30), nullable=False, server_default="chat_completion"),
        sa.Column("is_streaming", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("stream_error_stage", sa.String(length=30), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        # Model & routing
        sa.Column("requested_model", sa.String(length=120), nullable=False),
        sa.Column("selected_provider", sa.String(length=30), nullable=True),
        sa.Column("selected_model", sa.String(length=120), nullable=True),
        sa.Column("routing_policy", sa.String(length=50), nullable=True),
        sa.Column("fallback_provider", sa.String(length=30), nullable=True),
        sa.Column("fallback_model", sa.String(length=120), nullable=True),
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("provider_failure_reason", sa.String(length=240), nullable=True),
        sa.Column("circuit_breaker_outcome", sa.String(length=40), nullable=True),
        # Tokens & cost (never fabricate 0 for unconfigured pricing -> NULL)
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("usage_source", sa.String(length=20), nullable=False, server_default="unavailable"),
        sa.Column("cost_inr", sa.Numeric(precision=14, scale=6), nullable=True),
        sa.Column("pricing_status", sa.String(length=30), nullable=False, server_default="unconfigured"),
        # Cache
        sa.Column("cache_outcome", sa.String(length=20), nullable=False, server_default="bypass"),
        sa.Column("cache_lookup_ms", sa.Float(), nullable=True),
        sa.Column("cache_similarity", sa.Float(), nullable=True),
        sa.Column("cache_savings_estimate_inr", sa.Numeric(precision=14, scale=6), nullable=True),
        # Guardrails (categories/outcomes only — NEVER raw PII or prompt text)
        sa.Column("pii_detected", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("pii_categories", _JSON_VARIANT, nullable=False, server_default="[]"),
        sa.Column("blocked_topic_outcome", sa.String(length=40), nullable=True),
        sa.Column("prompt_injection_outcome", sa.String(length=40), nullable=True),
        sa.Column("output_redaction_outcome", sa.String(length=40), nullable=True),
        sa.Column("json_schema_outcome", sa.String(length=40), nullable=True),
        sa.Column("repair_retry_outcome", sa.String(length=40), nullable=True),
        # Prompt & Eval links (IDs/version numbers only — NO variables or dataset content)
        sa.Column("prompt_id", sa.Uuid(), nullable=True),
        sa.Column("prompt_version", sa.Integer(), nullable=True),
        sa.Column("eval_run_id", sa.Uuid(), nullable=True),
        sa.Column("eval_combination_id", sa.Uuid(), nullable=True),
        # Timing breakdown
        sa.Column("gateway_overhead_ms", sa.Float(), nullable=True),
        sa.Column("provider_duration_ms", sa.Float(), nullable=True),
        sa.Column("queue_enqueue_ms", sa.Float(), nullable=True),
        sa.Column("worker_processing_ms", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE", name="fk_request_traces_team_id"),
        sa.ForeignKeyConstraint(["api_key_id"], ["api_keys.id"], ondelete="SET NULL", name="fk_request_traces_api_key_id"),
        sa.PrimaryKeyConstraint("id", name="pk_request_traces"),
        sa.UniqueConstraint("request_id", name="uq_request_traces_request_id"),
        sa.CheckConstraint(
            "usage_source IN ('provider', 'estimated', 'unavailable')",
            name="ck_request_traces_usage_source",
        ),
        sa.CheckConstraint(
            "pricing_status IN ('configured', 'unconfigured', 'requires_confirmation')",
            name="ck_request_traces_pricing_status",
        ),
        sa.CheckConstraint(
            "cache_outcome IN ('hit', 'miss', 'bypass')",
            name="ck_request_traces_cache_outcome",
        ),
    )

    op.create_index("ix_request_traces_team_id", "request_traces", ["team_id"], unique=False)
    op.create_index("ix_request_traces_request_id", "request_traces", ["request_id"], unique=True)
    op.create_index("ix_request_traces_timestamp", "request_traces", ["timestamp"], unique=False)
    op.create_index("ix_request_traces_provider", "request_traces", ["selected_provider"], unique=False)
    op.create_index("ix_request_traces_model", "request_traces", ["selected_model"], unique=False)
    op.create_index("ix_request_traces_status", "request_traces", ["status"], unique=False)
    op.create_index("ix_request_traces_eval_run_id", "request_traces", ["eval_run_id"], unique=False)
    op.create_index("ix_request_traces_team_timestamp", "request_traces", ["team_id", "timestamp"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_request_traces_team_timestamp", table_name="request_traces")
    op.drop_index("ix_request_traces_eval_run_id", table_name="request_traces")
    op.drop_index("ix_request_traces_status", table_name="request_traces")
    op.drop_index("ix_request_traces_model", table_name="request_traces")
    op.drop_index("ix_request_traces_provider", table_name="request_traces")
    op.drop_index("ix_request_traces_timestamp", table_name="request_traces")
    op.drop_index("ix_request_traces_request_id", table_name="request_traces")
    op.drop_index("ix_request_traces_team_id", table_name="request_traces")
    op.drop_table("request_traces")
