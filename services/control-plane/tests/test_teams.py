"""Tests for team creation, listing, and detail endpoints."""

from __future__ import annotations

import uuid


async def test_create_list_get_team(cp_env):
    create_resp = await cp_env.client.post(
        "/api/teams",
        json={
            "name": "Payments Core",
            "default_provider": "gemini",
            "rpm_limit": 120,
            "budget_inr": 50000,
            "blocked_topics": ["pii"],
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["slug"] == "payments-core"
    assert created["status"] == "active"
    assert created["policy"]["default_provider"] == "gemini"
    assert created["policy"]["rpm_limit"] == 120
    assert created["active_key_count"] == 1
    assert created["initial_api_key"]["api_key"].startswith("tmt_")
    assert "key_hash" not in str(created)

    list_resp = await cp_env.client.get("/api/teams")
    assert list_resp.status_code == 200
    teams = list_resp.json()
    assert len(teams) == 1
    assert "initial_api_key" not in teams[0]
    assert "key_hash" not in str(teams[0])

    get_resp = await cp_env.client.get(f"/api/teams/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json()["slug"] == "payments-core"


async def test_duplicate_team_slug_returns_409(cp_env):
    payload = {"name": "Logistics", "slug": "logistics-team"}
    assert (await cp_env.client.post("/api/teams", json=payload)).status_code == 201
    dup = await cp_env.client.post("/api/teams", json=payload)
    assert dup.status_code == 409


async def test_get_unknown_team_returns_404(cp_env):
    resp = await cp_env.client.get(f"/api/teams/{uuid.uuid4()}")
    assert resp.status_code == 404
