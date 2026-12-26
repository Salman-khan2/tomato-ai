"""M3 budgets, per-key RPM overrides, usage records, and budget reservations.

Revision ID: 0002_m3_budgets
Revises: 0001_initial_m1
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_m3_budgets"
down_revision: str | Sequence[str] | None = "0001_initial_m1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.add_column(sa.Column("monthly_token_budget", sa.BigInteger(), nullable=True))
        batch_op.add_column(
            sa.Column("daily_spend_limit_inr", sa.Numeric(precision=14, scale=4), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_team_policies_monthly_token_budget_non_negative",
            "monthly_token_budget IS NULL OR monthly_token_budget >= 0",
        )
        batch_op.create_check_constraint(
            "ck_team_policies_daily_spend_limit_non_negative",
            "daily_spend_limit_inr IS NULL OR daily_spend_limit_inr >= 0",
        )

    with op.batch_alter_table("api_keys") as batch_op:
        batch_op.add_column(sa.Column("rpm_limit", sa.Integer(), nullable=True))
        batch_op.create_check_constraint(
            "ck_api_keys_rpm_limit_positive",
            "rpm_limit IS NULL OR rpm_limit > 0",
        )

    op.create_table(
        "usage_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("usage_source", sa.String(length=20), nullable=False),
        sa.Column(
            "cost_inr",
            sa.Numeric(precision=14, scale=6),
            server_default="0.000000",
            nullable=False,
        ),
        sa.Column("pricing_status", sa.String(length=30), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("period_day", sa.String(length=10), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "usage_source IN ('provider', 'estimated', 'unavailable')",
            name="ck_usage_records_usage_source",
        ),
        sa.CheckConstraint(
            "pricing_status IN ('configured', 'unconfigured', 'requires_confirmation')",
            name="ck_usage_records_pricing_status",
        ),
        sa.CheckConstraint(
            "status IN ('completed', 'failed', 'stream_interrupted')",
            name="ck_usage_records_status",
        ),
        sa.CheckConstraint("input_tokens >= 0", name="ck_usage_records_input_non_negative"),
        sa.CheckConstraint("output_tokens >= 0", name="ck_usage_records_output_non_negative"),
        sa.CheckConstraint("total_tokens >= 0", name="ck_usage_records_total_non_negative"),
        sa.CheckConstraint("cost_inr >= 0", name="ck_usage_records_cost_non_negative"),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_usage_records_team_id_teams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_keys.id"],
            name="fk_usage_records_api_key_id_api_keys",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_usage_records"),
        sa.UniqueConstraint("request_id", name="uq_usage_records_request_id"),
    )
    op.create_index("ix_usage_records_request_id", "usage_records", ["request_id"], unique=True)
    op.create_index("ix_usage_records_team_id", "usage_records", ["team_id"], unique=False)
    op.create_index("ix_usage_records_api_key_id", "usage_records", ["api_key_id"], unique=False)
    op.create_index("ix_usage_records_period_month", "usage_records", ["period_month"], unique=False)
    op.create_index("ix_usage_records_period_day", "usage_records", ["period_day"], unique=False)
    op.create_index(
        "ix_usage_records_team_month",
        "usage_records",
        ["team_id", "period_month"],
        unique=False,
    )
    op.create_index(
        "ix_usage_records_team_day",
        "usage_records",
        ["team_id", "period_day"],
        unique=False,
    )

    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("reserved_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "reserved_inr",
            sa.Numeric(precision=14, scale=6),
            server_default="0.000000",
            nullable=False,
        ),
        sa.Column("actual_tokens", sa.BigInteger(), nullable=True),
        sa.Column("actual_inr", sa.Numeric(precision=14, scale=6), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("period_day", sa.String(length=10), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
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
        sa.CheckConstraint(
            "status IN ('active', 'reconciled', 'released', 'expired')",
            name="ck_budget_reservations_status",
        ),
        sa.CheckConstraint("reserved_tokens >= 0", name="ck_budget_reservations_tokens_non_negative"),
        sa.CheckConstraint("reserved_inr >= 0", name="ck_budget_reservations_inr_non_negative"),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_budget_reservations_team_id_teams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_keys.id"],
            name="fk_budget_reservations_api_key_id_api_keys",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_budget_reservations"),
        sa.UniqueConstraint("request_id", name="uq_budget_reservations_request_id"),
    )
    op.create_index("ix_budget_reservations_request_id", "budget_reservations", ["request_id"], unique=True)
    op.create_index("ix_budget_reservations_team_id", "budget_reservations", ["team_id"], unique=False)
    op.create_index("ix_budget_reservations_status", "budget_reservations", ["status"], unique=False)
    op.create_index("ix_budget_reservations_expires_at", "budget_reservations", ["expires_at"], unique=False)
    op.create_index(
        "ix_budget_reservations_team_status_month",
        "budget_reservations",
        ["team_id", "status", "period_month"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_budget_reservations_team_status_month", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_expires_at", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_status", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_team_id", table_name="budget_reservations")
    op.drop_index("ix_budget_reservations_request_id", table_name="budget_reservations")
    op.drop_table("budget_reservations")

    op.drop_index("ix_usage_records_team_day", table_name="usage_records")
    op.drop_index("ix_usage_records_team_month", table_name="usage_records")
    op.drop_index("ix_usage_records_period_day", table_name="usage_records")
    op.drop_index("ix_usage_records_period_month", table_name="usage_records")
    op.drop_index("ix_usage_records_api_key_id", table_name="usage_records")
    op.drop_index("ix_usage_records_team_id", table_name="usage_records")
    op.drop_index("ix_usage_records_request_id", table_name="usage_records")
    op.drop_table("usage_records")

    with op.batch_alter_table("api_keys") as batch_op:
        batch_op.drop_constraint("ck_api_keys_rpm_limit_positive", type_="check")
        batch_op.drop_column("rpm_limit")

    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.drop_constraint("ck_team_policies_daily_spend_limit_non_negative", type_="check")
        batch_op.drop_constraint("ck_team_policies_monthly_token_budget_non_negative", type_="check")
        batch_op.drop_column("daily_spend_limit_inr")
        batch_op.drop_column("monthly_token_budget")
