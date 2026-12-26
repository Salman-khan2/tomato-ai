"""End-to-end M1 integration verification: Alembic migration + Control Plane + Gateway."""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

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


def test_alembic_and_end_to_end_m1_flow(tmp_path: Path) -> None:
    """Runs migration -> team create -> gateway auth -> auto routing -> key revoke -> 401."""
    db_file = tmp_path / "m1_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)

    async def _run() -> None:
        # 1. Load Control Plane app and create a team (default_provider=gemini).
        _clear_app_modules()
        cp_path = str(REPO_ROOT / "services" / "control-plane")
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")

            cp_settings = cp_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="e2e-test-secret-key",
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings,
                db_manager=cp_db,
                redis_manager=_StubRedis(),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://control-plane"
            ) as cp_client:
                create_res = await cp_client.post(
                    "/api/teams",
                    json={"name": "Support Bots", "default_provider": "gemini"},
                )
                assert create_res.status_code == 201
                team_data = create_res.json()
                team_id = team_data["id"]
                key_id = team_data["initial_api_key"]["id"]
                raw_key = team_data["initial_api_key"]["api_key"]
            await cp_db.dispose()
        finally:
            sys.path.remove(cp_path)

        # 2. Load Gateway app pointing at the same migrated DB and invoke /v1/chat/completions.
        _clear_app_modules()
        gw_path = str(REPO_ROOT / "services" / "gateway")
        sys.path.insert(0, gw_path)
        try:
            gw_config = importlib.import_module("app.core.config")
            gw_db_mod = importlib.import_module("app.core.database")
            gw_main = importlib.import_module("app.main")
            gw_base = importlib.import_module("app.providers.base")
            gw_reg = importlib.import_module("app.providers.registry")

            class _FakeGemini(gw_base.LLMProvider):
                name = "gemini"
                default_model = "gemini-3.5-flash-lite"

                @property
                def is_configured(self) -> bool:
                    return True

                def supports_model(self, model: str) -> bool:
                    return model.startswith("gemini-")

                async def chat_completion(self, payload):
                    return {
                        "id": "chatcmpl-e2e",
                        "object": "chat.completion",
                        "created": 1734790000,
                        "model": payload["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "e2e ok"},
                                "finish_reason": "stop",
                            }
                        ],
                    }

                async def stream_chat_completion(self, payload):
                    yield {
                        "id": "chatcmpl-e2e-s",
                        "object": "chat.completion.chunk",
                        "created": 1734790000,
                        "model": payload["model"],
                        "choices": [
                            {"index": 0, "delta": {"content": "e2e"}, "finish_reason": "stop"}
                        ],
                    }

            gw_settings = gw_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="e2e-test-secret-key",
            )
            gw_db = gw_db_mod.DatabaseManager(gw_settings)
            gw_app = gw_main.create_app(
                settings=gw_settings,
                db_manager=gw_db,
                redis_manager=_StubRedis(),
                provider_registry=gw_reg.ProviderRegistry({"gemini": _FakeGemini()}),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gateway"
            ) as gw_client:
                resp = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "ping"}]},
                )
                assert resp.status_code == 200
                assert resp.headers["X-Tomato-Provider"] == "gemini"
                assert resp.json()["choices"][0]["message"]["content"] == "e2e ok"
            await gw_db.dispose()
        finally:
            sys.path.remove(gw_path)

        # 3. Revoke key via Control Plane.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            cp_config = importlib.import_module("app.core.config")
            cp_db_mod = importlib.import_module("app.core.database")
            cp_main = importlib.import_module("app.main")
            cp_settings = cp_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="e2e-test-secret-key",
            )
            cp_db = cp_db_mod.DatabaseManager(cp_settings)
            cp_app = cp_main.create_app(
                settings=cp_settings,
                db_manager=cp_db,
                redis_manager=_StubRedis(),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=cp_app), base_url="http://control-plane"
            ) as cp_client:
                rev = await cp_client.post(f"/api/teams/{team_id}/keys/{key_id}/revoke")
                assert rev.status_code == 200
                assert rev.json()["is_active"] is False
            await cp_db.dispose()
        finally:
            sys.path.remove(cp_path)

        # 4. Confirm Gateway rejects revoked key immediately.
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        try:
            gw_config = importlib.import_module("app.core.config")
            gw_db_mod = importlib.import_module("app.core.database")
            gw_main = importlib.import_module("app.main")
            gw_settings = gw_config.Settings(
                environment="test",
                database_url=db_url,
                secret_key="e2e-test-secret-key",
            )
            gw_db = gw_db_mod.DatabaseManager(gw_settings)
            gw_app = gw_main.create_app(
                settings=gw_settings,
                db_manager=gw_db,
                redis_manager=_StubRedis(),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gw_app), base_url="http://gateway"
            ) as gw_client:
                denied = await gw_client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json={"model": "auto", "messages": [{"role": "user", "content": "ping"}]},
                )
                assert denied.status_code == 401
            await gw_db.dispose()
        finally:
            sys.path.remove(gw_path)

    asyncio.run(_run())
