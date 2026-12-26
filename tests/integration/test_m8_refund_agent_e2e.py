"""End-to-end M8 integration test: Alembic 0001->0007 -> Team/Prompt -> Refund Agent -> Gateway -> M7 Trace."""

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
        if name in ("app", "tools") or name.startswith(("app.", "tools.")):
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


class _InMemoryStreamRedis:
    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._seq = 0
        self.client = self

    async def check_health(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None

    async def xadd(self, stream: str, fields: dict[str, str], **kwargs) -> str:
        self._seq += 1
        msg_id = f"{self._seq}-0"
        self.streams.setdefault(stream, []).append((msg_id, dict(fields)))
        return msg_id

    async def xlen(self, stream: str) -> int:
        return len(self.streams.get(stream, []))


def test_m8_refund_agent_full_gateway_prompt_guardrails_budget_and_trace_flow(tmp_path: Path) -> None:
    db_file = tmp_path / "m8_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)

    pricing_json = json.dumps(
        {
            "openai/gpt-5.4-mini": {
                "input_per_1m_inr": "10.00",
                "output_per_1m_inr": "20.00",
                "source": "e2e_test_fixture",
                "verified": True,
            }
        }
    )

    async def _run() -> None:
        redis_bus = _InMemoryStreamRedis()
        cp_path = str(REPO_ROOT / "services" / "control-plane")
        gw_path = str(REPO_ROOT / "services" / "gateway")
        ra_path = str(REPO_ROOT / "services" / "refund-agent")

        # 1. Create dedicated Refund Agent team & promote M6 prompt via Control Plane.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        cp_config = importlib.import_module("app.core.config")
        cp_db_mod = importlib.import_module("app.core.database")
        cp_main = importlib.import_module("app.main")
        cp_settings = cp_config.Settings(environment="test", database_url=db_url, secret_key="m8-e2e-secret")
        cp_db = cp_db_mod.DatabaseManager(cp_settings)
        cp_app = cp_main.create_app(settings=cp_settings, db_manager=cp_db, redis_manager=redis_bus)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cp_app), base_url="http://cp") as cp_client:
            team = (
                await cp_client.post(
                    "/api/teams",
                    json={"name": "Refund Agent", "default_provider": "openai", "budget_inr": 100},
                )
            ).json()
            team_id = team["id"]
            ra_api_key = team["initial_api_key"]["api_key"]
            prompt = (
                await cp_client.post(
                    f"/api/teams/{team_id}/prompts",
                    json={
                        "name": "refund-resolution-agent",
                        "template": "Refund assistant for {{customer_id}} (window={{refund_window_days}}d).",
                    },
                )
            ).json()
            promo = await cp_client.post(
                f"/api/teams/{team_id}/prompts/{prompt['id']}/versions/1/promote",
                headers={"X-Tomato-Actor": "m8-setup"},
            )
            assert promo.status_code == 200
        await cp_db.dispose()
        sys.path.remove(cp_path)

        # 2. Boot Gateway ASGI app with mock OpenAI provider performing a real tool-call cycle.
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        gw_config = importlib.import_module("app.core.config")
        gw_db_mod = importlib.import_module("app.core.database")
        gw_main = importlib.import_module("app.main")
        gw_obs = importlib.import_module("app.observability.tracer")
        gw_base = importlib.import_module("app.providers.base")
        gw_reg = importlib.import_module("app.providers.registry")

        class _ToolCallingProvider(gw_base.LLMProvider):
            name = "openai"
            default_model = "gpt-5.4-mini"

            def __init__(self) -> None:
                self.calls = 0

            @property
            def is_configured(self) -> bool:
                return True

            def supports_model(self, model: str) -> bool:
                return model.startswith("gpt-")

            async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
                self.calls += 1
                assert "Refund assistant for CUST-101" in payload["messages"][0]["content"]
                if self.calls == 1:
                    return {
                        "id": "chatcmpl-ra-1",
                        "object": "chat.completion",
                        "created": 1734790000,
                        "model": payload["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {
                                                "name": "check_refund_eligibility",
                                                "arguments": json.dumps(
                                                    {"order_id": "ORD-1001", "customer_id": "CUST-101"}
                                                ),
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                    }
                tool_msg = next(m for m in payload["messages"] if m.get("role") == "tool")
                data = json.loads(tool_msg["content"])
                assert data["eligible"] is True
                return {
                    "id": "chatcmpl-ra-2",
                    "object": "chat.completion",
                    "created": 1734790000,
                    "model": payload["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ORD-1001 is eligible for up to ₹2400.00 (simulated). Please confirm to proceed.",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 15, "total_tokens": 45},
                }

            async def stream_chat_completion(self, payload: dict[str, Any]):
                yield {}

        provider = _ToolCallingProvider()
        gw_settings = gw_config.Settings(
            environment="test",
            database_url=db_url,
            secret_key="m8-e2e-secret",
            model_pricing_json=pricing_json,
        )
        gw_db = gw_db_mod.DatabaseManager(gw_settings)
        gw_app = gw_main.create_app(
            settings=gw_settings,
            db_manager=gw_db,
            redis_manager=redis_bus,
            provider_registry=gw_reg.ProviderRegistry({"openai": provider}),
            trace_producer=gw_obs.TraceProducer(redis_bus, enabled=True, stream_key="tomato:traces"),
        )

        async def gw_caller(payload: dict[str, Any], headers: dict[str, str]):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gw"
            ) as c:
                r = await c.post("/v1/chat/completions", json=payload, headers=headers)
                return r.status_code, r.json(), dict(r.headers)

        # 3. Boot Refund Agent service, seed mock orders, run chat turn via Gateway ASGI caller.
        sys.path.remove(gw_path)
        _clear_app_modules()
        sys.path.insert(0, ra_path)
        try:
            ra_cfg_mod = importlib.import_module("app.config")
            ra_db_mod = importlib.import_module("app.database")
            ra_seed_mod = importlib.import_module("app.seed")
            ra_main = importlib.import_module("app.main")

            ra_settings = ra_cfg_mod.Settings(
                environment="test",
                database_url=db_url,
                refund_agent_api_key=ra_api_key,
                refund_agent_model="gpt-5.4-mini",
                refund_agent_use_prompt_registry=True,
            )
            ra_db = ra_db_mod.DatabaseManager(ra_settings)
            await ra_seed_mod.seed_sample_data(ra_db.session_factory)
            ra_app = ra_main.create_app(settings=ra_settings, db_manager=ra_db, gateway_caller=gw_caller)

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=ra_app), base_url="http://ra"
            ) as ra_client:
                resp = await ra_client.post(
                    "/api/chat",
                    json={
                        "customer_id": "CUST-101",
                        "messages": [{"role": "user", "content": "Check refund eligibility for ORD-1001"}],
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["prompt_version"] == "refund-resolution-agent:v1"
                assert len(body["gateway_request_ids"]) == 2
                assert body["tool_executions"][0]["result"]["eligible"] is True
                assert "confirm" in body["reply"].lower()

            # Both Gateway turns MUST have emitted M7 traces to Redis Stream!
            assert await redis_bus.xlen("tomato:traces") == 2
            tr0 = json.loads(redis_bus.streams["tomato:traces"][0][1]["event"])
            assert tr0["prompt_version"] == 1
            assert tr0["prompt_id"] == prompt["id"]
            assert tr0["cost_inr"] is not None
            await ra_db.dispose()
        finally:
            await gw_db.dispose()
            if ra_path in sys.path:
                sys.path.remove(ra_path)

    asyncio.run(_run())
