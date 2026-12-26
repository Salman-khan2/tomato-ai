"""Tests for Control Plane guardrails configuration and safe event reporting (M5)."""

from __future__ import annotations

import uuid

from app.core.models import GuardrailEvent


async def test_guardrails_config_update_and_isolation(cp_env):
    t1 = (await cp_env.client.post("/api/teams", json={"name": "Guard One"})).json()
    t2 = (await cp_env.client.post("/api/teams", json={"name": "Guard Two"})).json()

    upd = await cp_env.client.put(
        f"/api/teams/{t1['id']}/guardrails",
        json={
            "pii_redaction_enabled": True,
            "pii_restore_placeholders": False,
            "blocked_topics": ["medical", "legal"],
            "prompt_injection_action": "flag",
            "json_schema_repair_enabled": True,
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["blocked_topics"] == ["medical", "legal"]
    assert body["prompt_injection_action"] == "flag"

    # Team Two remains isolated with defaults.
    t2_cfg = (await cp_env.client.get(f"/api/teams/{t2['id']}/guardrails")).json()
    assert t2_cfg["blocked_topics"] == []
    assert t2_cfg["prompt_injection_action"] == "block"

    async with cp_env.db.session_factory() as session:
        session.add(
            GuardrailEvent(
                id=uuid.uuid4(),
                team_id=uuid.UUID(t1["id"]),
                request_id="req-gr-1",
                stage="input",
                rule_type="blocked_topic",
                action="blocked",
                detail="Blocked topic 'medical'",
            )
        )
        await session.commit()

    detail = (await cp_env.client.get(f"/api/teams/{t1['id']}/guardrails")).json()
    assert detail["blocked_count"] == 1
    assert len(detail["recent_events"]) == 1

    summary = (await cp_env.client.get("/api/teams/guardrails/summary")).json()
    assert len(summary) == 2
