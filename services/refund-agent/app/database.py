"""Async SQLAlchemy database manager for the Refund Agent service."""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings


class DatabaseManager:
    def __init__(self, settings: Settings) -> None:
        engine_kwargs: dict = {"pool_pre_ping": True}
        if not settings.database_url.startswith("sqlite"):
            engine_kwargs["pool_size"] = 5
            engine_kwargs["max_overflow"] = 10
        self.engine = create_async_engine(settings.database_url, **engine_kwargs)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as s:
            yield s

    async def check_health(self, *, verify_schema: bool = True) -> tuple[bool, str]:
        required_tables = (
            "customers",
            "orders",
            "order_items",
            "refunds",
            "refund_audit_logs",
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
        except Exception as exc:
            return False, f"db_unavailable: {type(exc).__name__}"

    async def dispose(self) -> None:
        await self.engine.dispose()
