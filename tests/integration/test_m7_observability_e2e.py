"""End-to-end M7 integration test: Alembic 0001->0006 -> Gateway XADD -> TraceWorker -> Control Plane APIs."""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "database" / "alembic.ini"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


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


class _InMemoryStreamRedis:
    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.hashes: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self.client = self

    async def check_health(self) -> tuple[bool, str]:
        return True, "ok"

    async def close(self) -> None:
        return None

    async def xgroup_create(self, stream: str, group: str, id: str = "0", mkstream: bool = True) -> None:
        self.streams.setdefault(stream, [])

    async def xadd(self, stream: str, fields: dict[str, str], **kwargs) -> str:
        self._seq += 1
        msg_id = f"{self._seq}-0"
        self.streams.setdefault(stream, []).append((msg_id, dict(fields)))
        return msg_id

    async def xlen(self, stream: str) -> int:
        return len(self.streams.get(stream, []))

    async def xack(self, stream: str, group: str, msg_id: str) -> int:
        return 1

    async def hdel(self, key: str, field: str) -> int:
        return 0

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        return amount

    async def hset(self, key: str, mapping: dict[str, Any]) -> int:
        self.hashes.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self.hashes.get(key, {}))

    async def xpending(self, stream: str, group: str) -> dict[str, int]:
        return {"pending": 0}

    async def xreadgroup(self, groupname: str, consumername: str, streams: dict[str, str], count: int, block: int):
        stream = next(iter(streams))
        entries = list(self.streams.get(stream, []))[:count]
        return [(stream, entries)] if entries else []


def test_m7_full_async_trace_pipeline_and_observability_api(tmp_path: Path) -> None:
    db_file = tmp_path / "m7_e2e.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    _run_migrations(db_url)

    async def _run() -> None:
        redis_bus = _InMemoryStreamRedis()
        cp_path = str(REPO_ROOT / "services" / "control-plane")
        gw_path = str(REPO_ROOT / "services" / "gateway")

        # 1. Create team via Control Plane.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        cp_config = importlib.import_module("app.core.config")
        cp_db_mod = importlib.import_module("app.core.database")
        cp_main = importlib.import_module("app.main")
        cp_settings = cp_config.Settings(environment="test", database_url=db_url, secret_key="m7-e2e-secret")
        cp_db = cp_db_mod.DatabaseManager(cp_settings)
        cp_app = cp_main.create_app(settings=cp_settings, db_manager=cp_db, redis_manager=redis_bus)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cp_app), base_url="http://cp") as cp_client:
            team = (await cp_client.post("/api/teams", json={"name": "M7 E2E Team", "default_provider": "openai"})).json()
            team_id = team["id"]
            api_key = team["initial_api_key"]["api_key"]

        # 2. Send chat completion through Gateway -> enqueues to Redis Stream (no sync DB trace write).
        sys.path.remove(cp_path)
        _clear_app_modules()
        sys.path.insert(0, gw_path)
        gw_config = importlib.import_module("app.core.config")
        gw_db_mod = importlib.import_module("app.core.database")
        gw_main = importlib.import_module("app.main")
        gw_obs = importlib.import_module("app.observability.tracer")
        gw_base = importlib.import_module("app.providers.base")
        gw_reg = importlib.import_module("app.providers.registry")

        class _StubProvider(gw_base.LLMProvider):
            name = "openai"
            default_model = "gpt-5.4-mini"

            @property
            def is_configured(self) -> bool:
                return True

            def supports_model(self, model: str) -> bool:
                return model.startswith("gpt-")

            async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
                return {
                    "id": "chatcmpl-m7-e2e",
                    "object": "chat.completion",
                    "created": 1734790000,
                    "model": payload["model"],
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Done"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
                }

            async def stream_chat_completion(self, payload: dict[str, Any]):
                yield {}

        gw_settings = gw_config.Settings(environment="test", database_url=db_url, secret_key="m7-e2e-secret")
        gw_db = gw_db_mod.DatabaseManager(gw_settings)
        gw_app = gw_main.create_app(
            settings=gw_settings,
            db_manager=gw_db,
            redis_manager=redis_bus,
            provider_registry=gw_reg.ProviderRegistry({"openai": _StubProvider()}),
            trace_producer=gw_obs.TraceProducer(redis_bus, enabled=True, stream_key="tomato:traces"),
        )
        eval_run_id = str(uuid.uuid4())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw_app), base_url="http://gw") as gw_client:
            resp = await gw_client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "X-Tomato-Eval-Run-Id": eval_run_id},
                json={"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "Ping"}]},
            )
            assert resp.status_code == 200
            req_id = resp.headers["X-Tomato-Request-Id"]

        assert await redis_bus.xlen("tomato:traces") == 1
        await gw_db.dispose()
        sys.path.remove(gw_path)

        # 3. Trace Worker consumes stream & persists to migrated SQLite DB.
        from services.workers.trace_worker.worker import TraceWorker

        worker = TraceWorker(redis_bus, cp_db.session_factory)
        await worker.ensure_group()
        processed = await worker.process_once()
        assert processed == 1
        await worker.publish_heartbeat()

        # 4. Query Control Plane Observability APIs.
        _clear_app_modules()
        sys.path.insert(0, cp_path)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cp_app), base_url="http://cp") as cp_client:
                summary = (await cp_client.get(f"/api/teams/{team_id}/observability/summary")).json()
                assert summary["total_requests"] == 1
                assert summary["successful_requests"] == 1
                assert summary["total_tokens"] == 20
                detail = (await cp_client.get(f"/api/teams/{team_id}/traces/{req_id}")).json()
                assert detail["eval_run_id"] == eval_run_id
                assert detail["request_type"] == "eval"
                queue = (await cp_client.get("/api/observability/queue")).json()
                assert queue["stream_length"] == 1
                assert queue["worker_stats"]["processed_count"] == "1"
        finally:
            await cp_db.dispose()
            if cp_path in sys.path:
                sys.path.remove(cp_path)

    asyncio.run(_run())
