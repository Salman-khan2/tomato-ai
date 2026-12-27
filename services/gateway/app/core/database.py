"""Async SQLAlchemy 2.x database engine and session management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def _normalize_database_url(url: str) -> str:
    """Normalize Render postgres:// / postgresql:// URLs and sslmode for asyncpg."""
    normalized = url.strip()
    if normalized.startswith("postgres://"):
        normalized = "postgresql+asyncpg://" + normalized[len("postgres://") :]
    elif normalized.startswith("postgresql://"):
        normalized = "postgresql+asyncpg://" + normalized[len("postgresql://") :]
    if normalized.startswith("postgresql+asyncpg://") and "sslmode=" in normalized:
        parts = urlsplit(normalized)
        query = [(k if k != "sslmode" else "ssl", v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        normalized = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return normalized


class DatabaseManager:
    """Owns the async SQLAlchemy engine and session factory."""

    def __init__(self, settings: Settings) -> None:
        db_url = _normalize_database_url(settings.database_url)
        engine_kwargs: dict[str, Any] = {
            "pool_pre_ping": True,
            "future": True,
        }
        if not db_url.startswith("sqlite"):
            engine_kwargs["pool_size"] = settings.db_pool_size
            engine_kwargs["max_overflow"] = settings.db_max_overflow

        self.engine: AsyncEngine = create_async_engine(db_url, **engine_kwargs)
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as db_session:
            yield db_session

    async def check_health(self, *, verify_schema: bool = True) -> tuple[bool, str]:
        required_tables = (
            "teams",
            "team_policies",
            "api_keys",
            "usage_records",
            "budget_reservations",
            "semantic_cache_entries",
            "guardrail_events",
            "prompts",
            "prompt_versions",
        )
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                if verify_schema:
                    dialect = conn.dialect.name
                    if dialect == "postgresql":
                        missing = []
                        for table in required_tables:
                            exists = (
                                await conn.execute(
                                    text("SELECT to_regclass(:name)"),
                                    {"name": f"public.{table}"},
                                )
                            ).scalar()
                            if exists is None:
                                missing.append(table)
                    else:
                        rows = (
                            await conn.execute(
                                text("SELECT name FROM sqlite_master WHERE type='table'")
                            )
                        ).scalars().all()
                        present = set(rows)
                        missing = [t for t in required_tables if t not in present]
                    if missing:
                        return False, f"schema_not_migrated: missing {', '.join(missing)}"
            return True, "ok"
        except Exception as exc:  # pragma: no cover - error detail sanitized
            return False, f"database_unavailable: {type(exc).__name__}"

    async def dispose(self) -> None:
        await self.engine.dispose()
