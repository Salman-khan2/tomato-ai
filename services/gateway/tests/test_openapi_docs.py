"""OpenAPI / Swagger DX tests for POST /v1/chat/completions."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.accounting.pricing import DEFAULT_MODEL_PRICING_JSON
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.models import Base, Prompt, PromptVersion
from app.core.schemas import BASIC_CHAT_EXAMPLE, CHAT_COMPLETION_OPENAPI_EXAMPLES
from app.main import create_app
from app.providers.registry import ProviderRegistry
from tests.conftest import FakeRedisManager, StubProvider, seed_team_and_key


def _build_app(tmp_path: Path):
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'openapi.db').as_posix()}",
        secret_key="test-secret-openapi-docs",
        model_pricing_json=DEFAULT_MODEL_PRICING_JSON,
    )
    db = DatabaseManager(cfg)
    registry = ProviderRegistry(
        {
            "openai": StubProvider("openai", "gpt-5.4-mini"),
            "gemini": StubProvider("gemini", "gemini-3.5-flash-lite"),
        }
    )
    app = create_app(
        settings=cfg,
        db_manager=db,
        redis_manager=FakeRedisManager(healthy=True),  # type: ignore[arg-type]
        provider_registry=registry,
    )
    return app, db


@pytest.mark.asyncio
async def test_openapi_schema_documents_required_optional_clean_examples_and_auth(
    tmp_path: Path,
) -> None:
    app, db = _build_app(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        schema = (await client.get("/openapi.json")).json()

    op = schema["paths"]["/v1/chat/completions"]["post"]
    # Bearer authentication stays attached.
    assert "BearerAuth" in schema["components"]["securitySchemes"]
    assert {"BearerAuth": []} in op.get("security", [])

    # Required vs optional fields match the actual API contract.
    req_schema = schema["components"]["schemas"]["ChatCompletionRequest"]
    assert req_schema["required"] == ["model", "messages"]
    assert "additionalProperties" not in req_schema
    for optional_field in (
        "temperature",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "tools",
        "tool_choice",
        "top_p",
        "stop",
        "prompt",
    ):
        assert optional_field in req_schema["properties"]
        assert optional_field not in req_schema["required"]

    assert req_schema["properties"]["stream"]["type"] == "boolean"
    assert req_schema["properties"]["stream"]["default"] is False
    assert "stream" not in req_schema["required"]

    msg_schema = schema["components"]["schemas"]["ChatCompletionMessage"]
    assert msg_schema["required"] == ["role"]
    assert "additionalProperties" not in msg_schema

    # Default clean example shows model, messages, and explicit stream: false for discoverability.
    examples = op["requestBody"]["content"]["application/json"]["examples"]
    assert list(examples.keys()) == ["basic", "streaming", "tool_calling", "registered_prompt"]
    assert examples["basic"]["value"] == {
        "model": "auto",
        "messages": [
            {
                "role": "user",
                "content": "Hello, explain what Tomato AI does.",
            }
        ],
        "stream": False,
    }
    assert examples["basic"]["value"]["stream"] is False
    assert "change `stream` from `false` to `true`" in examples["basic"]["description"]
    assert req_schema["example"] == BASIC_CHAT_EXAMPLE
    assert examples["streaming"]["value"]["stream"] is True
    assert "tools" in examples["tool_calling"]["value"]
    assert "prompt" in examples["registered_prompt"]["value"]
    await db.dispose()


@pytest.mark.asyncio
async def test_all_swagger_examples_work_and_auth_remains_mandatory(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    raw_key = "tmt_openapi_test_key_0001"
    async with db.session_factory() as session:
        team, _ = await seed_team_and_key(session, slug="openapi-team", raw_key=raw_key)
        prompt = Prompt(
            id=uuid.uuid4(),
            team_id=team.id,
            name="refund-resolution-agent",
            description="Sample prompt matching Swagger example",
            tags=["refund"],
        )
        version = PromptVersion(
            id=uuid.uuid4(),
            prompt_id=prompt.id,
            team_id=team.id,
            version_number=1,
            template="You are a helpful refund assistant for {{brand}}.",
            required_variables=["brand"],
            optional_variables=[],
            default_values={},
            status="promoted",
        )
        prompt.promoted_version_id = version.id
        session.add_all([prompt, version])
        await session.commit()

    headers = {"Authorization": f"Bearer {raw_key}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. Authentication remains mandatory.
        unauth = await client.post("/v1/chat/completions", json=BASIC_CHAT_EXAMPLE)
        assert unauth.status_code == 401

        # 2. Basic example (explicit stream: false) returns standard OpenAI-compatible JSON.
        basic_resp = await client.post("/v1/chat/completions", headers=headers, json=BASIC_CHAT_EXAMPLE)
        assert basic_resp.status_code == 200
        assert basic_resp.json()["object"] == "chat.completion"

        # 2b. Omitting stream still works (stream remains optional, defaulting to false).
        omitted_stream_payload = {k: v for k, v in BASIC_CHAT_EXAMPLE.items() if k != "stream"}
        omitted_stream_resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json=omitted_stream_payload,
        )
        assert omitted_stream_resp.status_code == 200
        assert omitted_stream_resp.json()["object"] == "chat.completion"

        # 3. Extra OpenAI-compatible fields are still accepted at runtime (extra="allow").
        extra_resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={**BASIC_CHAT_EXAMPLE, "user": "developer-check"},
        )
        assert extra_resp.status_code == 200

        # 4. Streaming example works and emits progressive SSE chunks ending with data: [DONE].
        stream_payload = CHAT_COMPLETION_OPENAPI_EXAMPLES["streaming"]["value"]
        async with client.stream(
            "POST", "/v1/chat/completions", headers=headers, json=stream_payload
        ) as stream_resp:
            assert stream_resp.status_code == 200
            assert "text/event-stream" in stream_resp.headers["content-type"]
            body_text = (await stream_resp.aread()).decode("utf-8")
            events = [line[6:] for line in body_text.splitlines() if line.startswith("data: ")]
            assert len(events) >= 2
            assert events[-1] == "[DONE]"
            assert body_text.endswith("data: [DONE]\n\n")
            chunks = [json.loads(ev) for ev in events[:-1]]
            assert all(c["object"] == "chat.completion.chunk" for c in chunks)

        # 5. Tool-calling example works in both normal (stream: false) and streaming (stream: true) modes.
        tool_payload = CHAT_COMPLETION_OPENAPI_EXAMPLES["tool_calling"]["value"]
        tool_resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={**tool_payload, "stream": False},
        )
        assert tool_resp.status_code == 200
        tool_choice = tool_resp.json()["choices"][0]
        assert tool_choice["finish_reason"] == "tool_calls"
        assert tool_choice["message"]["tool_calls"][0]["type"] == "function"
        assert tool_choice["message"]["tool_calls"][0]["function"]["name"] == "get_order_status"

        async with client.stream(
            "POST",
            "/v1/chat/completions",
            headers=headers,
            json={**tool_payload, "stream": True},
        ) as tool_stream_resp:
            assert tool_stream_resp.status_code == 200
            assert "text/event-stream" in tool_stream_resp.headers["content-type"]
            tool_stream_text = (await tool_stream_resp.aread()).decode("utf-8")
            tool_events = [
                line[6:] for line in tool_stream_text.splitlines() if line.startswith("data: ")
            ]
            assert len(tool_events) >= 2
            assert tool_events[-1] == "[DONE]"
            first_tool_chunk = json.loads(tool_events[0])
            assert (
                first_tool_chunk["choices"][0]["delta"]["tool_calls"][0]["function"]["name"]
                == "get_order_status"
            )

        # 6. Registered prompt example works.
        prompt_payload = CHAT_COMPLETION_OPENAPI_EXAMPLES["registered_prompt"]["value"]
        prompt_resp = await client.post("/v1/chat/completions", headers=headers, json=prompt_payload)
        assert prompt_resp.status_code == 200

    await db.dispose()
