"""Real PostgreSQL concurrent budget reservation integration test (M3).

Auto-skipped when TEST_DATABASE_URL is unset or PostgreSQL is unreachable.
Run against live PostgreSQL with::

    $env:TEST_DATABASE_URL = "postgresql+asyncpg://tomato:<pw>@localhost:5432/tomato_ai"
    pytest tests/integration/test_postgres_budget_concurrency.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_PATH = str(REPO_ROOT / "services" / "gateway")
ALEMBIC_INI = REPO_ROOT / "database" / "alembic.ini"


@pytest.mark.asyncio
async def test_postgres_concurrent_budget_reservations_zero_overspend() -> None:
    db_url = os.getenv("TEST_DATABASE_URL", "")
    if not db_url.startswith("postgresql+asyncpg://"):
        pytest.skip("Set TEST_DATABASE_URL=postgresql+asyncpg://... to run live PostgreSQL concurrency test.")

    # Verify PostgreSQL connectivity first.
    probe_engine = create_async_engine(db_url)
    try:
        async with probe_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await probe_engine.dispose()
        pytest.skip(f"Live PostgreSQL unreachable: {type(exc).__name__}")
    finally:
        await probe_engine.dispose()

    # Apply Alembic migrations (0001 -> 0002).
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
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

    from app.accounting.budgets import BudgetExceededError, BudgetManager
    from app.accounting.pricing import PricingRegistry
    from app.accounting.tokens import TokenUsage
    from app.core.models import ApiKey, Team, TeamPolicy, UsageRecord

    engine = create_async_engine(db_url, pool_size=15, max_overflow=5)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    pricing = PricingRegistry.from_json(
        json.dumps(
            {
                "openai/gpt-5.4-mini": {
                    "input_per_1m_inr": "1000.00",
                    "output_per_1m_inr": "1000.00",
                    "source": "pg_concurrency_test",
                    "verified": True,
                }
            }
        )
    )
    manager = BudgetManager(session_factory, pricing, reservation_ttl_seconds=60)
    team_id = uuid.uuid4()
    key_id = uuid.uuid4()

    try:
        async with session_factory() as session:
            session.add(
                Team(
                    id=team_id,
                    name="PG Concurrency Test",
                    slug=f"pg-conc-{uuid.uuid4().hex[:8]}",
                    status="active",
                )
            )
            session.add(
                TeamPolicy(
                    id=uuid.uuid4(),
                    team_id=team_id,
                    routing_policy="openai_only",
                    default_provider="openai",
                    rpm_limit=1000,
                    budget_inr=Decimal("0.25"),  # Fits strictly 2 reservations of ₹0.10 each.
                    monthly_token_budget=250,
                    blocked_topics=[],
                )
            )
            session.add(
                ApiKey(
                    id=key_id,
                    team_id=team_id,
                    name="pg-test-key",
                    key_prefix="tmt_pgtest00",
                    key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                    is_active=True,
                )
            )
            await session.commit()

        async def _reserve(i: int):
            return await manager.reserve(
                request_id=f"pg-req-{team_id.hex[:8]}-{i}",
                team_id=team_id,
                api_key_id=key_id,
                provider="openai",
                model="gpt-5.4-mini",
                estimated_input_tokens=50,
                reserved_output_tokens=50,
            )

        outcomes = await asyncio.gather(*[_reserve(i) for i in range(10)], return_exceptions=True)
        allowed = [o for o in outcomes if not isinstance(o, Exception)]
        denied = [o for o in outcomes if isinstance(o, BudgetExceededError)]
        assert len(allowed) == 2
        assert len(denied) == 8

        # Duplicate concurrent reconcile must yield strictly 1 UsageRecord.
        usage = TokenUsage(input_tokens=40, output_tokens=20, total_tokens=60, usage_source="provider")
        await asyncio.gather(
            manager.reconcile(allowed[0], provider="openai", model="gpt-5.4-mini", usage=usage),
            manager.reconcile(allowed[0], provider="openai", model="gpt-5.4-mini", usage=usage),
        )
        async with session_factory() as session:
            rows = (
                await session.execute(
                    select(UsageRecord).where(UsageRecord.request_id == allowed[0].request_id)
                )
            ).scalars().all()
            assert len(rows) == 1

        # Release second reservation so expired/released recovery frees full allowance.
        await manager.release(allowed[1])
        stale_handle = await manager.reserve(
            request_id=f"pg-stale-{team_id.hex[:8]}",
            team_id=team_id,
            api_key_id=key_id,
            provider="openai",
            model="gpt-5.4-mini",
            estimated_input_tokens=50,
            reserved_output_tokens=50,
            now=datetime.now(timezone.utc) - timedelta(minutes=10),
        )
        assert stale_handle is not None
        recovered = await manager.reserve(
            request_id=f"pg-recovered-{team_id.hex[:8]}",
            team_id=team_id,
            api_key_id=key_id,
            provider="openai",
            model="gpt-5.4-mini",
            estimated_input_tokens=50,
            reserved_output_tokens=50,
        )
        assert recovered is not None
    finally:
        async with session_factory() as session:
            await session.execute(delete(Team).where(Team.id == team_id))
            await session.commit()
        await engine.dispose()
