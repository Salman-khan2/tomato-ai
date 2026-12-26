"""Shared pytest fixtures for Gateway tests."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import ApiKey, Base, Team, TeamPolicy
from app.main import create_app
from app.providers.base import LLMProvider
from app.providers.registry import ProviderRegistry


class FakeRedisManager:
    """In-memory stub simulating healthy or unhealthy Redis connectivity."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    async def check_health(self) -> tuple[bool, str]:
        return (True, "ok") if self.healthy else (False, "redis_unavailable: ConnectionError")

    async def close(self) -> None:
        return None


class StubProvider(LLMProvider):
    """Deterministic stub provider recording requests without external API calls."""

    def __init__(
        self,
        name: str,
        default_model: str,
        *,
        configured: bool = True,
        tool_call_mode: bool = False,
    ) -> None:
        self.name = name
        self.default_model = default_model
        self._configured = configured
        self.tool_call_mode = tool_call_mode
        self.calls: list[dict[str, Any]] = []

    @property
    def is_configured(self) -> bool:
        return self._configured

    def supports_model(self, model: str) -> bool:
        lower = model.lower()
        if self.name == "openai":
            return lower == self.default_model.lower() or lower.startswith("gpt-")
        return lower == self.default_model.lower() or lower.startswith("gemini-")

    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        if self.tool_call_mode or payload.get("tools"):
            return {
                "id": f"chatcmpl-{self.name}-tool",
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
                                    "id": "call_abc123",
                                    "type": "function",
                                    "function": {
                                        "name": "get_order_status",
                                        "arguments": '{"order_id":"ORD-42"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
            }

        return {
            "id": f"chatcmpl-{self.name}-001",
            "object": "chat.completion",
            "created": 1734790000,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": f"Hello from {self.name} ({payload['model']})",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16},
        }

    async def stream_chat_completion(
        self, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(payload)
        if payload.get("tools"):
            yield {
                "id": f"chatcmpl-{self.name}-stream-tool",
                "object": "chat.completion.chunk",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_stream_1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_order_status",
                                        "arguments": '{"order_id":"ORD-7"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ],
            }
            yield {
                "id": f"chatcmpl-{self.name}-stream-tool",
                "object": "chat.completion.chunk",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
            }
            return

        for token in ["Hello", " from ", self.name]:
            yield {
                "id": f"chatcmpl-{self.name}-stream",
                "object": "chat.completion.chunk",
                "created": 1734790000,
                "model": payload["model"],
                "choices": [{"index": 0, "delta": {"content": token}, "finish_reason": None}],
            }
        yield {
            "id": f"chatcmpl-{self.name}-stream",
            "object": "chat.completion.chunk",
            "created": 1734790000,
            "model": payload["model"],
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }


@dataclass
class GatewayTestEnv:
    client: httpx.AsyncClient
    db: DatabaseManager
    redis: FakeRedisManager
    openai_provider: StubProvider
    gemini_provider: StubProvider


async def seed_team_and_key(
    session: AsyncSession,
    *,
    slug: str,
    raw_key: str,
    default_provider: str = "openai",
    is_active: bool = True,
    team_status: str = "active",
    budget_inr: int = 0,
) -> tuple[Team, ApiKey]:
    team = Team(
        id=uuid.uuid4(),
        name=slug.replace("-", " ").title(),
        slug=slug,
        status=team_status,
    )
    policy = TeamPolicy(
        id=uuid.uuid4(),
        team=team,
        routing_policy="default",
        default_provider=default_provider,
        rpm_limit=60,
        budget_inr=budget_inr,
        blocked_topics=[],
    )
    key = ApiKey(
        id=uuid.uuid4(),
        team=team,
        name="test-key",
        key_prefix=raw_key[:12],
        key_hash=hashlib.sha256(raw_key.encode("utf-8")).hexdigest(),
        is_active=is_active,
    )
    session.add_all([team, policy, key])
    await session.commit()
    return team, key


@pytest_asyncio.fixture
async def gateway_env(tmp_path) -> AsyncIterator[GatewayTestEnv]:
    db_file = tmp_path / "gateway_test.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://localhost:6379/0",
        secret_key="test-secret-key-value",
        openai_model="gpt-5.4-mini",
        gemini_model="gemini-3.5-flash-lite",
    )
    db = DatabaseManager(settings)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    redis = FakeRedisManager(healthy=True)
    openai_stub = StubProvider("openai", "gpt-5.4-mini")
    gemini_stub = StubProvider("gemini", "gemini-3.5-flash-lite")
    registry = ProviderRegistry({"openai": openai_stub, "gemini": gemini_stub})

    app = create_app(
        settings=settings,
        db_manager=db,
        redis_manager=redis,  # type: ignore[arg-type]
        provider_registry=registry,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield GatewayTestEnv(
            client=client,
            db=db,
            redis=redis,
            openai_provider=openai_stub,
            gemini_provider=gemini_stub,
        )

    await db.dispose()
