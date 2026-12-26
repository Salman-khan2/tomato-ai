"""Unit and API tests for M6 Prompt Registry, Datasets, and Evaluations in Control Plane."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest

from app.core.models import UsageRecord
from app.evaluations.scoring import score_case_output
from tests.conftest import ControlPlaneEnv


async def _create_team(cp_env: ControlPlaneEnv, name: str) -> dict[str, Any]:
    resp = await cp_env.client.post(
        "/api/teams",
        json={"name": name, "default_provider": "openai", "rpm_limit": 60, "budget_inr": 0},
    )
    assert resp.status_code == 201
    return resp.json()


def test_scoring_deterministic_and_rubric_heuristic_distinction() -> None:
    exact = score_case_output(
        output_text="Refund approved within 5 days.",
        expected_answer="Refund approved within 5 days.",
    )
    assert exact.passed is True
    assert exact.score == 1.0
    assert exact.scoring_method == "deterministic"

    props = score_case_output(
        output_text='{"status": "ok", "days": 5}',
        expected_properties={
            "contains": ["ok"],
            "not_contains": ["error"],
            "json_required_keys": ["status", "days"],
        },
    )
    assert props.passed is True
    assert props.scoring_method == "deterministic"

    rubric = score_case_output(
        output_text="Your refund request has been reviewed and processed politely.",
        rubric="refund processed politely",
    )
    assert rubric.scoring_method == "rubric_heuristic"
    assert rubric.passed is True
    assert rubric.details["note"].startswith("Heuristic term overlap")


@pytest.mark.asyncio
async def test_prompt_registry_immutable_versions_promote_rollback_and_isolation(
    cp_env: ControlPlaneEnv,
) -> None:
    team_a = await _create_team(cp_env, "Prompt Team A")
    team_b = await _create_team(cp_env, "Prompt Team B")

    create_resp = await cp_env.client.post(
        f"/api/teams/{team_a['id']}/prompts",
        json={
            "name": "order-summary",
            "description": "Summarize customer orders",
            "tags": ["orders", "v1"],
            "template": "Summarize order {{order_id}} for {{customer}}.",
        },
    )
    assert create_resp.status_code == 201
    prompt = create_resp.json()
    assert prompt["version_count"] == 1
    assert prompt["versions"][0]["required_variables"] == ["customer", "order_id"]
    assert prompt["versions"][0]["status"] == "draft"

    # Creating v2 keeps v1 immutable.
    v2_resp = await cp_env.client.post(
        f"/api/teams/{team_a['id']}/prompts/{prompt['id']}/versions",
        json={
            "template": "Provide concise summary for {{order_id}}.",
            "commit_message": "Shorten prompt",
        },
    )
    assert v2_resp.status_code == 201
    assert v2_resp.json()["version_number"] == 2

    v1_check = await cp_env.client.get(
        f"/api/teams/{team_a['id']}/prompts/{prompt['id']}/versions/1"
    )
    assert v1_check.status_code == 200
    assert v1_check.json()["template"] == "Summarize order {{order_id}} for {{customer}}."

    # Promote v2, recording actor.
    promo_v2 = await cp_env.client.post(
        f"/api/teams/{team_a['id']}/prompts/{prompt['id']}/versions/2/promote",
        headers={"X-Tomato-Actor": "alice@tomato.internal"},
    )
    assert promo_v2.status_code == 200
    assert promo_v2.json()["promoted_version_number"] == 2
    v2_entry = next(v for v in promo_v2.json()["versions"] if v["version_number"] == 2)
    assert v2_entry["status"] == "promoted"
    assert v2_entry["promoted_by"] == "alice@tomato.internal"
    assert v2_entry["promoted_at"] is not None

    # Roll back to v1 -> v2 becomes archived, v1 becomes promoted.
    rollback = await cp_env.client.post(
        f"/api/teams/{team_a['id']}/prompts/{prompt['id']}/versions/1/promote",
        json={"promoted_by": "bob@tomato.internal"},
    )
    assert rollback.status_code == 200
    assert rollback.json()["promoted_version_number"] == 1
    statuses = {v["version_number"]: v["status"] for v in rollback.json()["versions"]}
    assert statuses == {1: "promoted", 2: "archived"}

    # Team B cannot read or promote Team A's prompt.
    iso_get = await cp_env.client.get(f"/api/teams/{team_b['id']}/prompts/{prompt['id']}")
    assert iso_get.status_code == 404
    iso_list = await cp_env.client.get(f"/api/teams/{team_b['id']}/prompts")
    assert iso_list.status_code == 200
    assert iso_list.json() == []


@pytest.mark.asyncio
async def test_dataset_crud_and_snapshot_preservation(cp_env: ControlPlaneEnv) -> None:
    team_a = await _create_team(cp_env, "Eval DS Team A")
    team_b = await _create_team(cp_env, "Eval DS Team B")

    ds_resp = await cp_env.client.post(
        f"/api/teams/{team_a['id']}/datasets",
        json={
            "name": "refund-cases",
            "description": "Initial set",
            "cases": [
                {
                    "input_messages": [{"role": "user", "content": "Refund status?"}],
                    "expected_properties": {"contains": ["refund"]},
                }
            ],
        },
    )
    assert ds_resp.status_code == 201
    ds = ds_resp.json()
    assert ds["version"] == 1
    assert ds["case_count"] == 1

    # Updating cases bumps version.
    upd = await cp_env.client.put(
        f"/api/teams/{team_a['id']}/datasets/{ds['id']}",
        json={
            "cases": [
                {
                    "input_messages": [{"role": "user", "content": "Refund policy?"}],
                    "expected_properties": {"contains": ["days"]},
                },
                {
                    "input_messages": [{"role": "user", "content": "Cancel order?"}],
                    "expected_properties": {"contains": ["cancel"]},
                },
            ]
        },
    )
    assert upd.status_code == 200
    assert upd.json()["version"] == 2
    assert upd.json()["case_count"] == 2

    # Team B cannot read or delete Team A's dataset.
    assert (await cp_env.client.get(f"/api/teams/{team_b['id']}/datasets/{ds['id']}")).status_code == 404
    assert (await cp_env.client.delete(f"/api/teams/{team_b['id']}/datasets/{ds['id']}")).status_code == 404


@pytest.mark.asyncio
async def test_eval_run_execution_partial_failures_idempotency_and_unconfigured_cost(
    cp_env: ControlPlaneEnv,
) -> None:
    team = await _create_team(cp_env, "Eval Runner Team")
    team_id = team["id"]

    # Create prompt with v1 and v2.
    p = (
        await cp_env.client.post(
            f"/api/teams/{team_id}/prompts",
            json={"name": "reply-helper", "template": "v1: {{topic}}"},
        )
    ).json()
    v1_id = p["versions"][0]["id"]
    v2 = (
        await cp_env.client.post(
            f"/api/teams/{team_id}/prompts/{p['id']}/versions",
            json={"template": "v2: {{topic}}"},
        )
    ).json()
    v2_id = v2["id"]

    # Create dataset with 2 cases.
    ds = (
        await cp_env.client.post(
            f"/api/teams/{team_id}/datasets",
            json={
                "name": "smoke-2",
                "cases": [
                    {
                        "input_messages": [{"role": "user", "content": "q1"}],
                        "variables": {"topic": "billing"},
                        "expected_properties": {"contains": ["refund"]},
                    },
                    {
                        "input_messages": [{"role": "user", "content": "q2"}],
                        "variables": {"topic": "shipping"},
                        "expected_properties": {"contains": ["shipped"]},
                    },
                ],
            },
        )
    ).json()

    # Must enforce >= 2 distinct models.
    bad_models = await cp_env.client.post(
        f"/api/teams/{team_id}/evaluations",
        headers={"X-Tomato-Eval-Api-Key": team["initial_api_key"]["api_key"]},
        json={"dataset_id": ds["id"], "prompt_version_ids": [v1_id], "models": ["gpt-5.4-mini"]},
    )
    assert bad_models.status_code == 422

    # Inject mock gateway caller simulating:
    # - v1/gpt-5.4-mini: passes case 0, errors (503) on case 1
    # - v2/gemini-3.5-flash-lite: passes both, records unconfigured pricing -> cost_inr MUST be None
    seen_calls: list[dict[str, Any]] = []

    async def fake_caller(payload: dict[str, Any], headers: dict[str, str]):
        assert headers["X-Tomato-No-Cache"] == "true"
        seen_calls.append(payload)
        req_id = f"req_eval_{uuid.uuid4().hex[:12]}"
        model = payload["model"]
        user_q = payload["messages"][0]["content"]
        if model == "gpt-5.4-mini" and user_q == "q2":
            return 503, {"error": {"message": "Upstream timeout"}}, {"x-tomato-request-id": req_id}

        # Seed matching UsageRecord with unconfigured pricing to verify cost stays None.
        async with cp_env.db.session_factory() as s:
            s.add(
                UsageRecord(
                    id=uuid.uuid4(),
                    team_id=uuid.UUID(team_id),
                    api_key_id=uuid.UUID(team["initial_api_key"]["id"]),
                    request_id=req_id,
                    provider="openai" if model.startswith("gpt") else "gemini",
                    model=model,
                    input_tokens=12,
                    output_tokens=8,
                    total_tokens=20,
                    usage_source="provider",
                    cost_inr=Decimal("0.000000"),
                    pricing_status="unconfigured",
                    status="completed",
                    period_month="2026-12",
                    period_day="2026-12-22",
                )
            )
            await s.commit()

        content = "refund ok" if user_q == "q1" else "order shipped"
        return (
            200,
            {
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
            {
                "x-tomato-request-id": req_id,
                "x-tomato-provider": "openai" if model.startswith("gpt") else "gemini",
            },
        )

    cp_env.client._transport.app.state.eval_gateway_caller = fake_caller  # type: ignore[attr-defined]

    start_resp = await cp_env.client.post(
        f"/api/teams/{team_id}/evaluations",
        headers={"X-Tomato-Eval-Api-Key": team["initial_api_key"]["api_key"]},
        json={
            "dataset_id": ds["id"],
            "prompt_version_ids": [v1_id, v2_id],
            "models": ["gpt-5.4-mini", "gemini-3.5-flash-lite"],
            "idempotency_key": "idem-eval-1",
        },
    )
    assert start_resp.status_code == 202
    run_id = start_resp.json()["id"]

    # Re-sending with same idempotency_key returns existing run without spawning duplicates.
    dup_resp = await cp_env.client.post(
        f"/api/teams/{team_id}/evaluations",
        headers={"X-Tomato-Eval-Api-Key": team["initial_api_key"]["api_key"]},
        json={
            "dataset_id": ds["id"],
            "prompt_version_ids": [v1_id, v2_id],
            "models": ["gpt-5.4-mini", "gemini-3.5-flash-lite"],
            "idempotency_key": "idem-eval-1",
        },
    )
    assert dup_resp.status_code == 202
    assert dup_resp.json()["id"] == run_id

    # Await background task completion.
    tasks = list(getattr(cp_env.client._transport.app.state, "eval_tasks", []))  # type: ignore[attr-defined]
    if tasks:
        await asyncio.gather(*tasks)

    assert len(seen_calls) == 8  # 2 prompt versions * 2 models * 2 cases

    detail = (await cp_env.client.get(f"/api/teams/{team_id}/evaluations/{run_id}")).json()
    assert detail["status"] == "completed"
    assert detail["completed_tasks"] == 8
    assert detail["failed_tasks"] == 2  # q2 errored on gpt-5.4-mini for both v1 and v2

    # Unconfigured pricing MUST stay None (never fabricated 0.00).
    for combo in detail["combinations"]:
        assert combo["pricing_status"] == "unconfigured"
        assert combo["estimated_cost_inr"] is None

    # Compare endpoint returns trade-off summary.
    cmp_resp = await cp_env.client.get(f"/api/teams/{team_id}/evaluations/{run_id}/compare")
    assert cmp_resp.status_code == 200
    assert len(cmp_resp.json()["tradeoff_summary"]) >= 1

    # Deleting dataset preserves completed run snapshot.
    assert (await cp_env.client.delete(f"/api/teams/{team_id}/datasets/{ds['id']}")).status_code == 204
    after_del = (await cp_env.client.get(f"/api/teams/{team_id}/evaluations/{run_id}")).json()
    assert after_del["dataset_id"] is None
    assert after_del["dataset_name"] == "smoke-2"
