"""Shared pytest fixtures for Control Plane tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest_asyncio

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base
from app.main import create_app


class FakeRedisManager:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    async def check_health(self) -> tuple[bool, str]:
        return (True, "ok") if self.healthy else (False, "redis_unavailable")

    async def close(self) -> None:
        return None


@dataclass
class ControlPlaneEnv:
    client: httpx.AsyncClient
    db: DatabaseManager


@pytest_asyncio.fixture
async def cp_env(tmp_path) -> AsyncIterator[ControlPlaneEnv]:
    db_file = tmp_path / "control_plane_test.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://localhost:6379/0",
        secret_key="test-secret-key-value",
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=FakeRedisManager(),  # type: ignore[arg-type]
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield ControlPlaneEnv(client=client, db=db)

    await db.dispose()
