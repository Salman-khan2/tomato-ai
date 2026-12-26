"""M5 guardrails configuration columns and non-sensitive guardrail event audit log.

Revision ID: 0004_m5_guardrails
Revises: 0003_m4_semantic_cache
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_m5_guardrails"
down_revision: str | Sequence[str] | None = "0003_m4_semantic_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.add_column(
            sa.Column("pii_redaction_enabled", sa.Boolean(), server_default=sa.true(), nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "pii_restore_placeholders", sa.Boolean(), server_default=sa.false(), nullable=False
            )
        )
        batch_op.add_column(
            sa.Column(
                "prompt_injection_protection_enabled",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "prompt_injection_action",
                sa.String(length=20),
                server_default="block",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "json_schema_validation_enabled",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "json_schema_repair_enabled", sa.Boolean(), server_default=sa.true(), nullable=False
            )
        )
        batch_op.create_check_constraint(
            "ck_team_policies_injection_action",
            "prompt_injection_action IN ('block', 'flag')",
        )

    op.create_table(
        "guardrail_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=20), nullable=False),
        sa.Column("rule_type", sa.String(length=40), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("detail", sa.String(length=240), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("stage IN ('input', 'output')", name="ck_guardrail_events_stage"),
        sa.CheckConstraint(
            "action IN ('redacted', 'blocked', 'flagged', 'repaired')",
            name="ck_guardrail_events_action",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_guardrail_events_team_id_teams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_guardrail_events"),
    )
    op.create_index("ix_guardrail_events_team_id", "guardrail_events", ["team_id"], unique=False)
    op.create_index(
        "ix_guardrail_events_request_id", "guardrail_events", ["request_id"], unique=False
    )
    op.create_index(
        "ix_guardrail_events_created_at", "guardrail_events", ["created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_guardrail_events_created_at", table_name="guardrail_events")
    op.drop_index("ix_guardrail_events_request_id", table_name="guardrail_events")
    op.drop_index("ix_guardrail_events_team_id", table_name="guardrail_events")
    op.drop_table("guardrail_events")

    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.drop_constraint("ck_team_policies_injection_action", type_="check")
        batch_op.drop_column("json_schema_repair_enabled")
        batch_op.drop_column("json_schema_validation_enabled")
        batch_op.drop_column("prompt_injection_action")
        batch_op.drop_column("prompt_injection_protection_enabled")
        batch_op.drop_column("pii_restore_placeholders")
        batch_op.drop_column("pii_redaction_enabled")
