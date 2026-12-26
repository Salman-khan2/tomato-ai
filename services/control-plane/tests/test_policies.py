"""Tests for Control Plane team routing policy endpoints (M2)."""

from __future__ import annotations

import uuid


async def test_get_and_update_team_policy(cp_env):
    created = (
        await cp_env.client.post("/api/teams", json={"name": "Routing Team", "default_provider": "openai"})
    ).json()
    team_id = created["id"]

    get_resp = await cp_env.client.get(f"/api/teams/{team_id}/policy")
    assert get_resp.status_code == 200
    assert get_resp.json()["routing_policy"] == "default"

    update_resp = await cp_env.client.put(
        f"/api/teams/{team_id}/policy",
        json={"routing_policy": "reliability_first", "rpm_limit": 240},
    )
    assert update_resp.status_code == 200
    updated = update_resp.json()
    assert updated["routing_policy"] == "reliability_first"
    assert updated["rpm_limit"] == 240
    assert updated["default_provider"] == "openai"


async def test_update_policy_rejects_invalid_name(cp_env):
    created = (await cp_env.client.post("/api/teams", json={"name": "Policy Val Team"})).json()
    bad = await cp_env.client.put(
        f"/api/teams/{created['id']}/policy",
        json={"routing_policy": "invalid_mode"},
    )
    assert bad.status_code == 422


async def test_policy_accepts_best_quality(cp_env):
    created = (await cp_env.client.post("/api/teams", json={"name": "Quality Team"})).json()
    resp = await cp_env.client.put(
        f"/api/teams/{created['id']}/policy",
        json={"routing_policy": "best_quality"},
    )
    assert resp.status_code == 200
    assert resp.json()["routing_policy"] == "best_quality"


async def test_policy_unknown_team_returns_404(cp_env):
    resp = await cp_env.client.get(f"/api/teams/{uuid.uuid4()}/policy")
    assert resp.status_code == 404
