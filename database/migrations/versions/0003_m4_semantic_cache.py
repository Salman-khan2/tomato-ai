"""M4 semantic caching with PostgreSQL pgvector storage and per-team cache metrics.

Revision ID: 0003_m4_semantic_cache
Revises: 0002_m3_budgets
Create Date: 2026-12-22
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import UserDefinedType

revision: str = "0003_m4_semantic_cache"
down_revision: str | Sequence[str] | None = "0002_m3_budgets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


class _PGVector(UserDefinedType):
    """Lightweight pgvector column type avoiding a hard runtime dependency on the pgvector package."""

    cache_ok = True

    def __init__(self, dim: int = 1536) -> None:
        self.dim = dim

    def get_col_spec(self, **_kw) -> str:
        return f"vector({self.dim})"


def _json_type() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _vector_type(dim: int) -> sa.types.TypeEngine:
    return sa.JSON().with_variant(_PGVector(dim), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    default_dim = int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))

    if is_postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.add_column(
            sa.Column("cache_enabled", sa.Boolean(), server_default=sa.true(), nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "cache_similarity_threshold",
                sa.Float(),
                server_default="0.92",
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("cache_ttl_seconds", sa.Integer(), nullable=True))
        batch_op.create_check_constraint(
            "ck_team_policies_cache_threshold_range",
            "cache_similarity_threshold >= 0.5 AND cache_similarity_threshold <= 1.0",
        )
        batch_op.create_check_constraint(
            "ck_team_policies_cache_ttl_positive",
            "cache_ttl_seconds IS NULL OR cache_ttl_seconds > 0",
        )

    op.create_table(
        "semantic_cache_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("cache_key", sa.String(length=128), nullable=False),
        sa.Column("embedding", _vector_type(default_dim), nullable=False),
        sa.Column("embedding_model", sa.String(length=120), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("generation_config", _json_type(), server_default="{}", nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("cached_response", _json_type(), nullable=False),
        sa.Column("cache_metadata", _json_type(), server_default="{}", nullable=False),
        sa.Column("hit_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("embedding_dim > 0", name="ck_semantic_cache_embedding_dim_positive"),
        sa.CheckConstraint("hit_count >= 0", name="ck_semantic_cache_hit_count_non_negative"),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_semantic_cache_entries_team_id_teams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_semantic_cache_entries"),
        sa.UniqueConstraint("cache_key", name="uq_semantic_cache_entries_cache_key"),
    )
    op.create_index(
        "ix_semantic_cache_entries_cache_key", "semantic_cache_entries", ["cache_key"], unique=True
    )
    op.create_index(
        "ix_semantic_cache_entries_team_id", "semantic_cache_entries", ["team_id"], unique=False
    )
    op.create_index(
        "ix_semantic_cache_entries_fingerprint",
        "semantic_cache_entries",
        ["request_fingerprint"],
        unique=False,
    )
    op.create_index(
        "ix_semantic_cache_entries_expires_at",
        "semantic_cache_entries",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_semantic_cache_team_model_expires",
        "semantic_cache_entries",
        ["team_id", "embedding_model", "expires_at"],
        unique=False,
    )

    if is_postgres:
        # HNSW cosine index works immediately on empty tables without ivfflat training lists.
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_semantic_cache_embedding_hnsw "
            "ON semantic_cache_entries USING hnsw (embedding vector_cosine_ops)"
        )

    op.create_table(
        "cache_metrics",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("period_day", sa.String(length=10), nullable=False),
        sa.Column("lookups", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("hits", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("misses", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("errors", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("embedding_latency_ms_sum", sa.Float(), server_default="0", nullable=False),
        sa.Column("search_latency_ms_sum", sa.Float(), server_default="0", nullable=False),
        sa.Column("store_latency_ms_sum", sa.Float(), server_default="0", nullable=False),
        sa.Column("store_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("estimated_calls_avoided", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "estimated_savings_inr",
            sa.Numeric(precision=14, scale=6),
            server_default="0.000000",
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_cache_metrics_team_id_teams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_cache_metrics"),
        sa.UniqueConstraint("team_id", "period_day", name="uq_cache_metrics_team_day"),
    )
    op.create_index("ix_cache_metrics_team_id", "cache_metrics", ["team_id"], unique=False)
    op.create_index("ix_cache_metrics_period_day", "cache_metrics", ["period_day"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    op.drop_index("ix_cache_metrics_period_day", table_name="cache_metrics")
    op.drop_index("ix_cache_metrics_team_id", table_name="cache_metrics")
    op.drop_table("cache_metrics")

    if is_postgres:
        op.execute("DROP INDEX IF EXISTS ix_semantic_cache_embedding_hnsw")

    op.drop_index("ix_semantic_cache_team_model_expires", table_name="semantic_cache_entries")
    op.drop_index("ix_semantic_cache_entries_expires_at", table_name="semantic_cache_entries")
    op.drop_index("ix_semantic_cache_entries_fingerprint", table_name="semantic_cache_entries")
    op.drop_index("ix_semantic_cache_entries_team_id", table_name="semantic_cache_entries")
    op.drop_index("ix_semantic_cache_entries_cache_key", table_name="semantic_cache_entries")
    op.drop_table("semantic_cache_entries")

    with op.batch_alter_table("team_policies") as batch_op:
        batch_op.drop_constraint("ck_team_policies_cache_ttl_positive", type_="check")
        batch_op.drop_constraint("ck_team_policies_cache_threshold_range", type_="check")
        batch_op.drop_column("cache_ttl_seconds")
        batch_op.drop_column("cache_similarity_threshold")
        batch_op.drop_column("cache_enabled")
