"""M6 Prompt Registry & Evaluation System tables.

Revision ID: 0005_m6_prompts_and_evals
Revises: 0004_m5_guardrails
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_m6_prompts_and_evals"
down_revision: str | Sequence[str] | None = "0004_m5_guardrails"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "prompts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500), server_default="", nullable=False),
        sa.Column("tags", _json_type(), server_default="[]", nullable=False),
        sa.Column("promoted_version_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_prompts_team_id_teams", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_prompts"),
        sa.UniqueConstraint("team_id", "name", name="uq_prompts_team_name"),
    )
    op.create_index("ix_prompts_team_id", "prompts", ["team_id"], unique=False)
    op.create_index("ix_prompts_promoted_version_id", "prompts", ["promoted_version_id"], unique=False)

    op.create_table(
        "prompt_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("prompt_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column("required_variables", _json_type(), server_default="[]", nullable=False),
        sa.Column("optional_variables", _json_type(), server_default="[]", nullable=False),
        sa.Column("default_values", _json_type(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("commit_message", sa.String(length=240), server_default="", nullable=False),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promoted_by", sa.String(length=120), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("version_number > 0", name="ck_prompt_versions_positive"),
        sa.CheckConstraint(
            "status IN ('draft', 'promoted', 'archived')",
            name="ck_prompt_versions_status",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["prompts.id"],
            name="fk_prompt_versions_prompt_id_prompts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_prompt_versions_team_id_teams", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_prompt_versions"),
        sa.UniqueConstraint("prompt_id", "version_number", name="uq_prompt_versions_num"),
    )
    op.create_index("ix_prompt_versions_prompt_id", "prompt_versions", ["prompt_id"], unique=False)
    op.create_index("ix_prompt_versions_team_id", "prompt_versions", ["team_id"], unique=False)

    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500), server_default="", nullable=False),
        sa.Column("category", sa.String(length=60), server_default="general", nullable=False),
        sa.Column("tags", _json_type(), server_default="[]", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("version > 0", name="ck_eval_datasets_version_positive"),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_eval_datasets_team_id_teams", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_datasets"),
        sa.UniqueConstraint("team_id", "name", name="uq_eval_datasets_team_name"),
    )
    op.create_index("ix_eval_datasets_team_id", "eval_datasets", ["team_id"], unique=False)

    op.create_table(
        "eval_dataset_cases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("case_index", sa.Integer(), nullable=False),
        sa.Column("input_messages", _json_type(), nullable=False),
        sa.Column("variables", _json_type(), server_default="{}", nullable=False),
        sa.Column("expected_answer", sa.Text(), nullable=True),
        sa.Column("expected_properties", _json_type(), nullable=True),
        sa.Column("rubric", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=60), nullable=True),
        sa.Column("tags", _json_type(), server_default="[]", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["eval_datasets.id"],
            name="fk_eval_dataset_cases_dataset_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_dataset_cases"),
    )
    op.create_index(
        "ix_eval_dataset_cases_dataset_id", "eval_dataset_cases", ["dataset_id"], unique=False
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("dataset_snapshot", _json_type(), nullable=False),
        sa.Column("prompt_version_ids", _json_type(), nullable=False),
        sa.Column("models", _json_type(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("total_tasks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_tasks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_tasks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_eval_runs_status",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_eval_runs_team_id_teams", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["eval_datasets.id"],
            name="fk_eval_runs_dataset_id_eval_datasets",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_runs"),
        sa.UniqueConstraint("idempotency_key", name="uq_eval_runs_idempotency_key"),
    )
    op.create_index("ix_eval_runs_team_id", "eval_runs", ["team_id"], unique=False)
    op.create_index("ix_eval_runs_status", "eval_runs", ["status"], unique=False)
    op.create_index("ix_eval_runs_dataset_id", "eval_runs", ["dataset_id"], unique=False)

    op.create_table(
        "eval_combination_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_version_id", sa.Uuid(), nullable=True),
        sa.Column("prompt_label", sa.String(length=160), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=True),
        sa.Column("scoring_method", sa.String(length=30), server_default="deterministic", nullable=False),
        sa.Column("judge_model", sa.String(length=120), nullable=True),
        sa.Column("accuracy_score", sa.Float(), nullable=True),
        sa.Column("passed_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("avg_latency_ms", sa.Float(), nullable=True),
        sa.Column("p50_latency_ms", sa.Float(), nullable=True),
        sa.Column("p95_latency_ms", sa.Float(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("usage_source", sa.String(length=20), server_default="unavailable", nullable=False),
        sa.Column("estimated_cost_inr", sa.Numeric(precision=14, scale=6), nullable=True),
        sa.Column("pricing_status", sa.String(length=30), server_default="unconfigured", nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["eval_runs.id"], name="fk_eval_combo_run_id", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_combination_results"),
        sa.UniqueConstraint("run_id", "prompt_label", "model", name="uq_eval_combo_run_prompt_model"),
    )
    op.create_index("ix_eval_combo_run_id", "eval_combination_results", ["run_id"], unique=False)
    op.create_index(
        "ix_eval_combo_prompt_version_id",
        "eval_combination_results",
        ["prompt_version_id"],
        unique=False,
    )

    op.create_table(
        "eval_case_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("combination_id", sa.Uuid(), nullable=False),
        sa.Column("case_index", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("scoring_method", sa.String(length=30), nullable=False),
        sa.Column("rubric", sa.Text(), nullable=True),
        sa.Column("judge_model", sa.String(length=120), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("usage_source", sa.String(length=20), server_default="unavailable", nullable=False),
        sa.Column("cost_inr", sa.Numeric(precision=14, scale=6), nullable=True),
        sa.Column("pricing_status", sa.String(length=30), server_default="unconfigured", nullable=False),
        sa.Column("response_preview", sa.Text(), nullable=True),
        sa.Column("details", _json_type(), server_default="{}", nullable=False),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('passed', 'failed', 'error')",
            name="ck_eval_case_results_status",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["eval_runs.id"], name="fk_eval_case_run_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["combination_id"],
            ["eval_combination_results.id"],
            name="fk_eval_case_combo_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_eval_case_results"),
        sa.UniqueConstraint("combination_id", "case_index", name="uq_eval_case_combo_idx"),
    )
    op.create_index("ix_eval_case_results_run_id", "eval_case_results", ["run_id"], unique=False)
    op.create_index(
        "ix_eval_case_results_combo_id", "eval_case_results", ["combination_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_eval_case_results_combo_id", table_name="eval_case_results")
    op.drop_index("ix_eval_case_results_run_id", table_name="eval_case_results")
    op.drop_table("eval_case_results")

    op.drop_index("ix_eval_combo_prompt_version_id", table_name="eval_combination_results")
    op.drop_index("ix_eval_combo_run_id", table_name="eval_combination_results")
    op.drop_table("eval_combination_results")

    op.drop_index("ix_eval_runs_dataset_id", table_name="eval_runs")
    op.drop_index("ix_eval_runs_status", table_name="eval_runs")
    op.drop_index("ix_eval_runs_team_id", table_name="eval_runs")
    op.drop_table("eval_runs")

    op.drop_index("ix_eval_dataset_cases_dataset_id", table_name="eval_dataset_cases")
    op.drop_table("eval_dataset_cases")

    op.drop_index("ix_eval_datasets_team_id", table_name="eval_datasets")
    op.drop_table("eval_datasets")

    op.drop_index("ix_prompt_versions_team_id", table_name="prompt_versions")
    op.drop_index("ix_prompt_versions_prompt_id", table_name="prompt_versions")
    op.drop_table("prompt_versions")

    op.drop_index("ix_prompts_promoted_version_id", table_name="prompts")
    op.drop_index("ix_prompts_team_id", table_name="prompts")
    op.drop_table("prompts")
