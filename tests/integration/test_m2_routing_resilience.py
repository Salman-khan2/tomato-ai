"""End-to-end M2 integration test: policy update -> circuit breaker trip -> direct failover."""

from __future__ import annotations

import asyncio
import importlib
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


class _InMemoryRedis:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self._store.get(key)

    async def set(self, key: str, value: Any, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self._store:
            return False
        self._store[key] = str(value)
        return True

    async def incr(self, key: str) -> int:
        val = int(self._store.get(key, "0")) + 1
        self._store[key] = str(val)
        return val

    async def expire(self, key: str, _seconds: int) -> bool:
        return key in self._store

    async def delete(self, *keys: str) -> int:
        for key in keys:
            self._store.pop(key, None)
        return len(keys)


class _StubRedisManager:
    def __init__(self, client: _InMemoryRedis) -> None:
        self.client = client

    async def check_health(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None


def test_m2_policy_update_and_circuit_breaker_failover(tmp_path: Path) -> None:
    db_file = tmp_path / "m2_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)
    shared_redis = _InMemoryRedis()

    async def _run() -> None:
        cp_path = str(REPO_ROOT / "services" / "control-plane")
        gw_path = str(REPO_ROOT / "services" / "gateway")

        # 1. Create team and switch routing policy to reliability_first via Control Plane.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")
            cp_settings = cp_config.Settings(
                environment="test", database_url=db_url, secret_key="m2-e2e-secret"
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings, db_manager=cp_db, redis_manager=_StubRedisManager(shared_redis)
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://cp"
            ) as cp_client:
                team = (
                    await cp_client.post(
                        "/api/teams",
                        json={"name": "Checkout M2", "default_provider": "openai"},
                    )
                ).json()
                team_id = team["id"]
                raw_key = team["initial_api_key"]["api_key"]
                pol = await cp_client.put(
                    f"/api/teams/{team_id}/policy",
                    json={"routing_policy": "reliability_first"},
                )
                assert pol.status_code == 200
                assert pol.json()["routing_policy"] == "reliability_first"
            await cp_db.dispose()
        finally:
            sys.path.remove(cp_path)

        # 2. Gateway fails OpenAI once -> trips breaker -> fails over to Gemini.
        #    Second request skips OpenAI directly (1 attempt) via reliability_first.
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        try:
            gw_config = importlib.import_module("app.core.config")
            gw_db_mod = importlib.import_module("app.core.database")
            gw_main = importlib.import_module("app.main")
            gw_base = importlib.import_module("app.providers.base")
            gw_reg = importlib.import_module("app.providers.registry")

            openai_calls = 0

            class _DownOpenAI(gw_base.LLMProvider):
                name = "openai"
                default_model = "gpt-5.4-mini"

                @property
                def is_configured(self) -> bool:
                    return True

                def supports_model(self, model: str) -> bool:
                    return model.startswith("gpt-")

                async def chat_completion(self, payload):
                    nonlocal openai_calls
                    openai_calls += 1
                    raise gw_base.ProviderTimeoutError("openai")

                async def stream_chat_completion(self, payload):  # pragma: no cover
                    if False:
                        yield {}

            class _HealthyGemini(gw_base.LLMProvider):
                name = "gemini"
                default_model = "gemini-3.5-flash-lite"

                @property
                def is_configured(self) -> bool:
                    return True

                def supports_model(self, model: str) -> bool:
                    return model.startswith("gemini-")

                async def chat_completion(self, payload):
                    return {
                        "id": "chatcmpl-gem-m2",
                        "object": "chat.completion",
                        "created": 1734790000,
                        "model": payload["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "served-by-gemini"},
                                "finish_reason": "stop",
                            }
                        ],
                    }

                async def stream_chat_completion(self, payload):  # pragma: no cover
                    if False:
                        yield {}

            gw_settings = gw_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="m2-e2e-secret",
                routing_max_retries=0,
                routing_retry_base_delay_seconds=0.0,
                circuit_breaker_failure_threshold=1,
            )
            gw_db = gw_db_mod.DatabaseManager(gw_settings)
            gw_app = gw_main.create_app(
                settings=gw_settings,
                db_manager=gw_db,
                redis_manager=_StubRedisManager(shared_redis),
                provider_registry=gw_reg.ProviderRegistry(
                    {"openai": _DownOpenAI(), "gemini": _HealthyGemini()}
                ),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gw"
            ) as gw_client:
                first = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert first.status_code == 200
                assert first.headers["X-Tomato-Provider"] == "gemini"
                assert first.headers["X-Tomato-Fallback-Used"] == "true"
                assert openai_calls == 1

                second = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "hi again"}]},
                )
                assert second.status_code == 200
                assert second.headers["X-Tomato-Provider"] == "gemini"
                assert second.headers["X-Tomato-Attempts"] == "1"
                assert second.headers["X-Tomato-Routing-Policy"] == "reliability_first"
                # OpenAI was completely bypassed while OPEN.
                assert openai_calls == 1
            await gw_db.dispose()
        finally:
            sys.path.remove(gw_path)

    asyncio.run(_run())
