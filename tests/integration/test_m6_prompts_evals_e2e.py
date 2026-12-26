"""End-to-end M6 integration test: Alembic 0001->0005 -> Prompts -> Eval via real Gateway ASGI -> Promote."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "database" / "alembic.ini"


def _clear_app_modules() -> None:
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]


def _run_migrations(db_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "upgrade", "head"],
        env=env,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Alembic upgrade failed: {result.stderr}\n{result.stdout}"


class _StubRedis:
    async def check_health(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None


def test_m6_full_pipeline_prompt_eval_guardrails_accounting_and_promote(tmp_path: Path) -> None:
    db_file = tmp_path / "m6_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)

    pricing_json = json.dumps(
        {
            "openai/gpt-5.4-mini": {
                "input_per_1m_inr": "10.00",
                "output_per_1m_inr": "20.00",
                "source": "e2e_test_fixture",
                "verified": True,
            },
            "gemini/gemini-3.5-flash-lite": {
                "input_per_1m_inr": "5.00",
                "output_per_1m_inr": "10.00",
                "source": "e2e_test_fixture",
                "verified": True,
            },
        }
    )

    async def _run() -> None:
        gw_path = str(REPO_ROOT / "services" / "gateway")
        cp_path = str(REPO_ROOT / "services" / "control-plane")

        # 1. Boot Gateway ASGI app backed by the migrated DB.
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        gw_config = importlib.import_module("app.core.config")
        gw_db_mod = importlib.import_module("app.core.database")
        gw_main = importlib.import_module("app.main")
        gw_base = importlib.import_module("app.providers.base")
        gw_reg = importlib.import_module("app.providers.registry")

        class _MockProvider(gw_base.LLMProvider):
            def __init__(self, name: str, default_model: str) -> None:
                self.name = name
                self.default_model = default_model
                self.seen: list[dict[str, Any]] = []

            @property
            def is_configured(self) -> bool:
                return True

            def supports_model(self, model: str) -> bool:
                return (
                    model.startswith("gpt-")
                    if self.name == "openai"
                    else model.startswith("gemini-")
                )

            async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
                self.seen.append(payload)
                sys_msg = payload["messages"][0]["content"]
                marker = "v2-concise" if "CONCISE_V2" in sys_msg else "v1-verbose"
                return {
                    "id": f"chatcmpl-{self.name}-m6",
                    "object": "chat.completion",
                    "created": 1734790000,
                    "model": payload["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": f"Refund approved ({marker}).",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                }

            async def stream_chat_completion(self, payload: dict[str, Any]):
                yield {}

        oa = _MockProvider("openai", "gpt-5.4-mini")
        gm = _MockProvider("gemini", "gemini-3.5-flash-lite")
        gw_settings = gw_config.Settings(
            environment="test",
            database_url=db_url,
            secret_key="m6-e2e-secret",
            model_pricing_json=pricing_json,
        )
        gw_db = gw_db_mod.DatabaseManager(gw_settings)
        gw_app = gw_main.create_app(
            settings=gw_settings,
            db_manager=gw_db,
            redis_manager=_StubRedis(),
            provider_registry=gw_reg.ProviderRegistry({"openai": oa, "gemini": gm}),
        )

        # Save gateway caller using live Gateway ASGI transport.
        async def gateway_caller(payload: dict[str, Any], headers: dict[str, str]):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gw"
            ) as client:
                r = await client.post("/v1/chat/completions", json=payload, headers=headers)
                return r.status_code, r.json(), dict(r.headers)

        # 2. Boot Control Plane ASGI app against the same migrated DB.
        sys.path.remove(gw_path)
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")
            cp_settings = cp_config.Settings(
                environment="test", database_url=db_url, secret_key="m6-e2e-secret"
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings, db_manager=cp_db, redis_manager=_StubRedis()
            )
            cp_app.state.eval_gateway_caller = gateway_caller

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://cp"
            ) as cp_client:
                team = (
                    await cp_client.post(
                        "/api/teams",
                        json={
                            "name": "M6 E2E Team",
                            "default_provider": "openai",
                            "budget_inr": 100,
                        },
                    )
                ).json()
                team_id = team["id"]
                api_key = team["initial_api_key"]["api_key"]

                # Create prompt v1 + v2 (neither promoted yet).
                p = (
                    await cp_client.post(
                        f"/api/teams/{team_id}/prompts",
                        json={"name": "refund-assistant", "template": "Helpful {{brand}} agent."},
                    )
                ).json()
                v1_id = p["versions"][0]["id"]
                v2 = (
                    await cp_client.post(
                        f"/api/teams/{team_id}/prompts/{p['id']}/versions",
                        json={"template": "CONCISE_V2 {{brand}} agent."},
                    )
                ).json()
                v2_id = v2["id"]

                # Create dataset containing PII to confirm M5 redaction runs during eval.
                ds = (
                    await cp_client.post(
                        f"/api/teams/{team_id}/datasets",
                        json={
                            "name": "refund-e2e",
                            "cases": [
                                {
                                    "input_messages": [
                                        {
                                            "role": "user",
                                            "content": "Refund user alice@example.com please",
                                        }
                                    ],
                                    "variables": {"brand": "Tomato"},
                                    "expected_properties": {"contains": ["Refund approved"]},
                                }
                            ],
                        },
                    )
                ).json()

                # Start evaluation comparing v1 & v2 across gpt-5.4-mini & gemini-3.5-flash-lite.
                start = await cp_client.post(
                    f"/api/teams/{team_id}/evaluations",
                    headers={"X-Tomato-Eval-Api-Key": api_key},
                    json={
                        "dataset_id": ds["id"],
                        "prompt_version_ids": [v1_id, v2_id],
                        "models": ["gpt-5.4-mini", "gemini-3.5-flash-lite"],
                    },
                )
                assert start.status_code == 202
                run_id = start.json()["id"]
                await asyncio.gather(*list(cp_app.state.eval_tasks))

                # Confirm M5 PII redaction occurred before hitting both providers!
                assert len(oa.seen) == 2
                assert len(gm.seen) == 2
                for seen_payload in [*oa.seen, *gm.seen]:
                    user_text = seen_payload["messages"][1]["content"]
                    assert "alice@example.com" not in user_text
                    assert "[EMAIL_1]" in user_text

                # Confirm real M3 budget & pricing accounted on combos.
                cmp_resp = await cp_client.get(f"/api/teams/{team_id}/evaluations/{run_id}/compare")
                assert cmp_resp.status_code == 200
                combos = cmp_resp.json()["combinations"]
                assert len(combos) == 4
                for c in combos:
                    assert c["passed_cases"] == 1
                    assert c["accuracy_score"] == 1.0
                    assert c["estimated_cost_inr"] is not None

                # Promote v2 without restarting Gateway and verify live resolution switches to v2!
                promo = await cp_client.post(
                    f"/api/teams/{team_id}/prompts/{p['id']}/versions/2/promote",
                    headers={"X-Tomato-Actor": "e2e-lead"},
                )
                assert promo.status_code == 200

            # Call Gateway with no explicit version -> MUST now serve promoted v2.
            status_code, body, headers = await gateway_caller(
                {
                    "model": "gpt-5.4-mini",
                    "messages": [{"role": "user", "content": "Refund status"}],
                    "prompt": {"name": "refund-assistant", "variables": {"brand": "Tomato"}},
                },
                {"Authorization": f"Bearer {api_key}"},
            )
            assert status_code == 200
            assert {k.lower(): v for k, v in headers.items()}["x-tomato-prompt-version"] == "refund-assistant:v2"
            assert "v2-concise" in body["choices"][0]["message"]["content"]

            await cp_db.dispose()
            await gw_db.dispose()
        finally:
            if cp_path in sys.path:
                sys.path.remove(cp_path)

    asyncio.run(_run())
