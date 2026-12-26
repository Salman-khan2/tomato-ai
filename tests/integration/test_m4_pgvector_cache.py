"""Real PostgreSQL + pgvector semantic cache integration test (M4).

Auto-skipped when TEST_DATABASE_URL is unset or PostgreSQL is unreachable.
Run with::

    $env:TEST_DATABASE_URL = "postgresql+asyncpg://tomato:<pw>@localhost:5432/tomato_ai"
    pytest tests/integration/test_m4_pgvector_cache.py -v
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_PATH = str(REPO_ROOT / "services" / "gateway")
ALEMBIC_INI = REPO_ROOT / "database" / "alembic.ini"


@pytest.mark.asyncio
async def test_postgres_pgvector_semantic_cache_lookup_and_isolation() -> None:
    db_url = os.getenv("TEST_DATABASE_URL", "")
    if not db_url.startswith("postgresql+asyncpg://"):
        pytest.skip("Set TEST_DATABASE_URL=postgresql+asyncpg://... to run live pgvector test.")

    probe = create_async_engine(db_url)
    try:
        async with probe.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await probe.dispose()
        pytest.skip(f"Live PostgreSQL unreachable: {type(exc).__name__}")
    finally:
        await probe.dispose()

    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["EMBEDDING_DIMENSIONS"] = "4"
    mig = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "upgrade", "head"],
        env=env,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert mig.returncode == 0, f"Alembic upgrade failed: {mig.stderr}\n{mig.stdout}"

    if GATEWAY_PATH not in sys.path:
        sys.path.insert(0, GATEWAY_PATH)

    from app.cache.store import SemanticCacheStore
    from app.core.models import Team

    engine = create_async_engine(db_url)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    store = SemanticCacheStore(session_factory, default_ttl_seconds=120)
    team_a = uuid.uuid4()
    team_b = uuid.uuid4()

    try:
        async with session_factory() as session:
            ext = (await session.execute(text("SELECT extname FROM pg_extension WHERE extname='vector'"))).scalar_one_or_none()
            assert ext == "vector"
            session.add_all(
                [
                    Team(id=team_a, name="PG Cache A", slug=f"pg-ca-{team_a.hex[:8]}", status="active"),
                    Team(id=team_b, name="PG Cache B", slug=f"pg-cb-{team_b.hex[:8]}", status="active"),
                ]
            )
            await session.commit()

        await store.store(
            team_id=team_a,
            embedding=[1.0, 0.0, 0.0, 0.0],
            embedding_model="pg-test-v1",
            embedding_dim=4,
            request_fingerprint="fp-pg",
            model="gpt-5.4-mini",
            generation_config={},
            cached_response={"choices": [{"message": {"role": "assistant", "content": "pgvector ok"}, "finish_reason": "stop"}]},
            cache_metadata={"estimated_cost_inr": "0.01"},
        )

        hit = await store.lookup(
            team_id=team_a,
            embedding=[0.99, 0.14, 0.0, 0.0],
            embedding_model="pg-test-v1",
            embedding_dim=4,
            request_fingerprint="fp-pg",
            similarity_threshold=0.92,
        )
        assert hit is not None
        assert hit.similarity >= 0.92

        isolated = await store.lookup(
            team_id=team_b,
            embedding=[1.0, 0.0, 0.0, 0.0],
            embedding_model="pg-test-v1",
            embedding_dim=4,
            request_fingerprint="fp-pg",
            similarity_threshold=0.5,
        )
        assert isolated is None
    finally:
        async with session_factory() as session:
            await session.execute(delete(Team).where(Team.id.in_([team_a, team_b])))
            await session.commit()
        await engine.dispose()
