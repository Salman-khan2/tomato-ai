"""Tests for Control Plane budgets, usage reporting, and per-key RPM overrides (M3)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from app.core.models import UsageRecord


async def test_budget_crud_usage_isolation_and_key_limit(cp_env):
    t1 = (await cp_env.client.post("/api/teams", json={"name": "Team One"})).json()
    t2 = (await cp_env.client.post("/api/teams", json={"name": "Team Two"})).json()
    t1_id, t2_id = t1["id"], t2["id"]

    # Update Team One budget.
    upd = await cp_env.client.put(
        f"/api/teams/{t1_id}/budget",
        json={
            "monthly_token_budget": 100000,
            "budget_inr": 5000,
            "daily_spend_limit_inr": 250,
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["monthly_token_budget"] == 100000
    assert Decimal(body["monthly_budget_inr"]) == Decimal("5000.00")
    assert Decimal(body["daily_spend_limit_inr"]) == Decimal("250.0000")
    assert body["remaining_tokens_month"] == 100000

    # Insert usage for Team One only.
    async with cp_env.db.session_factory() as session:
        session.add(
            UsageRecord(
                id=uuid.uuid4(),
                request_id="req-cp-t1",
                team_id=uuid.UUID(t1_id),
                api_key_id=uuid.UUID(t1["initial_api_key"]["id"]),
                provider="openai",
                model="gpt-5.4-mini",
                input_tokens=400,
                output_tokens=100,
                total_tokens=500,
                usage_source="provider",
                cost_inr=Decimal("10.000000"),
                pricing_status="configured",
                status="completed",
                period_month=body["period_month"],
                period_day=body["period_day"],
            )
        )
        await session.commit()

    # Team One reflects usage; Team Two remains at 0 (isolated).
    b1 = (await cp_env.client.get(f"/api/teams/{t1_id}/budget")).json()
    b2 = (await cp_env.client.get(f"/api/teams/{t2_id}/budget")).json()
    assert b1["tokens_consumed_month"] == 500
    assert b1["remaining_tokens_month"] == 99500
    assert Decimal(b1["spend_inr_month"]) == Decimal("10.000000")
    assert b1["provider_usage_requests"] == 1
    assert b2["tokens_consumed_month"] == 0

    # Summary endpoint returns both teams.
    summary = (await cp_env.client.get("/api/teams/budgets/summary")).json()
    assert len(summary) == 2

    # Usage endpoint isolates records per team.
    u1 = (await cp_env.client.get(f"/api/teams/{t1_id}/usage")).json()
    u2 = (await cp_env.client.get(f"/api/teams/{t2_id}/usage")).json()
    assert len(u1) == 1
    assert u1[0]["request_id"] == "req-cp-t1"
    assert len(u2) == 0

    # Create key with custom RPM limit and update it.
    k = (
        await cp_env.client.post(
            f"/api/teams/{t1_id}/keys",
            json={"name": "burst-key", "rpm_limit": 15},
        )
    ).json()
    assert k["rpm_limit"] == 15

    lim = await cp_env.client.put(
        f"/api/teams/{t1_id}/keys/{k['id']}/limit",
        json={"rpm_limit": 45},
    )
    assert lim.status_code == 200
    assert lim.json()["rpm_limit"] == 45
