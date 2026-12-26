"""End-to-end M3 integration test: migrations 0001+0002 -> budgets -> usage -> 429."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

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


class _StubRedisManager:
    async def check_health(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None


def test_m3_migrations_budget_reconciliation_and_exceeded_429(tmp_path: Path) -> None:
    db_file = tmp_path / "m3_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)

    pricing_json = json.dumps(
        {
            "openai/gpt-5.4-mini": {
                "input_per_1m_inr": "100.00",
                "output_per_1m_inr": "200.00",
                "source": "e2e_test_fixture",
                "verified": True,
            }
        }
    )

    async def _run() -> None:
        cp_path = str(REPO_ROOT / "services" / "control-plane")
        gw_path = str(REPO_ROOT / "services" / "gateway")

        # 1. Create team & configure tight monthly token budget via Control Plane.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")
            cp_settings = cp_config.Settings(
                environment="test", database_url=db_url, secret_key="m3-e2e-secret"
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings, db_manager=cp_db, redis_manager=_StubRedisManager()
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://cp"
            ) as cp_client:
                team = (
                    await cp_client.post(
                        "/api/teams",
                        json={"name": "Orders M3", "default_provider": "openai"},
                    )
                ).json()
                team_id = team["id"]
                raw_key = team["initial_api_key"]["api_key"]
                upd = await cp_client.put(
                    f"/api/teams/{team_id}/budget",
                    json={"monthly_token_budget": 100, "budget_inr": 50},
                )
                assert upd.status_code == 200
            await cp_db.dispose()
        finally:
            sys.path.remove(cp_path)

        # 2. Call Gateway -> succeeds & reconciles provider usage; second call exceeds token budget (429).
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        try:
            gw_config = importlib.import_module("app.core.config")
            gw_db_mod = importlib.import_module("app.core.database")
            gw_main = importlib.import_module("app.main")
            gw_base = importlib.import_module("app.providers.base")
            gw_reg = importlib.import_module("app.providers.registry")

            class _FakeOpenAI(gw_base.LLMProvider):
                name = "openai"
                default_model = "gpt-5.4-mini"

                @property
                def is_configured(self) -> bool:
                    return True

                def supports_model(self, model: str) -> bool:
                    return model.startswith("gpt-")

                async def chat_completion(self, payload):
                    return {
                        "id": "chatcmpl-m3",
                        "object": "chat.completion",
                        "created": 1734790000,
                        "model": payload["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "ok"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                    }

                async def stream_chat_completion(self, payload):  # pragma: no cover
                    if False:
                        yield {}

            gw_settings = gw_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="m3-e2e-secret",
                model_pricing_json=pricing_json,
            )
            gw_db = gw_db_mod.DatabaseManager(gw_settings)
            gw_app = gw_main.create_app(
                settings=gw_settings,
                db_manager=gw_db,
                redis_manager=_StubRedisManager(),
                provider_registry=gw_reg.ProviderRegistry({"openai": _FakeOpenAI()}),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gw"
            ) as gw_client:
                ok = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50},
                )
                assert ok.status_code == 200
                assert ok.headers["X-Tomato-Usage-Source"] == "provider"

                exceeded = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50},
                )
                assert exceeded.status_code == 429
                assert exceeded.json()["error"]["code"] == "token_budget_exceeded"
            await gw_db.dispose()
        finally:
            sys.path.remove(gw_path)

        # 3. Verify Control Plane reflects reconciled tokens & exact INR cost (50*100 + 20*200)/1e6 = 0.009.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")
            cp_settings = cp_config.Settings(
                environment="test", database_url=db_url, secret_key="m3-e2e-secret"
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings, db_manager=cp_db, redis_manager=_StubRedisManager()
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://cp"
            ) as cp_client:
                budget = (await cp_client.get(f"/api/teams/{team_id}/budget")).json()
                assert budget["tokens_consumed_month"] == 70
                assert budget["remaining_tokens_month"] == 30
                assert Decimal(budget["spend_inr_month"]) == Decimal("0.009000")
                assert budget["provider_usage_requests"] == 1
            await cp_db.dispose()
        finally:
            sys.path.remove(cp_path)

    asyncio.run(_run())
