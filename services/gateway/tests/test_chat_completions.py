"""Tests for /v1/chat/completions: non-streaming, SSE streaming, and tool calls."""

from __future__ import annotations

import json

from tests.conftest import seed_team_and_key


async def test_non_streaming_completion_openai_structure(gateway_env):
    raw_key = "tmt_12345678_nonstream_openai_key"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="checkout", raw_key=raw_key, default_provider="openai")

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "gpt-5.4-mini",
            "messages": [{"role": "user", "content": "Summarize order policy"}],
            "temperature": 0.2,
            "max_tokens": 128,
            "stream": False,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["object"] == "chat.completion"
    assert data["model"] == "gpt-5.4-mini"
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert "Hello from openai" in data["choices"][0]["message"]["content"]
    assert data["usage"]["total_tokens"] == 16
    assert gateway_env.openai_provider.calls[0]["temperature"] == 0.2
    assert gateway_env.openai_provider.calls[0]["max_tokens"] == 128


async def test_streaming_sse_completion(gateway_env):
    raw_key = "tmt_87654321_streaming_gemini_key"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="search", raw_key=raw_key, default_provider="gemini")

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["X-Tomato-Provider"] == "gemini"

    events = [line[6:] for line in resp.text.splitlines() if line.startswith("data: ")]
    assert events[-1] == "[DONE]"
    chunks = [json.loads(item) for item in events[:-1]]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    content = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert content == "Hello from gemini"


async def test_tool_call_response_preserved_non_streaming(gateway_env):
    raw_key = "tmt_deadbeef_tool_call_key"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="refunds", raw_key=raw_key, default_provider="openai")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_order_status",
                "parameters": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                },
            },
        }
    ]
    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Where is ORD-42?"}],
            "tools": tools,
        },
    )
    assert resp.status_code == 200
    choice = resp.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    tc = choice["message"]["tool_calls"][0]
    assert tc["id"] == "call_abc123"
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "get_order_status"
    assert json.loads(tc["function"]["arguments"]) == {"order_id": "ORD-42"}


async def test_tool_call_response_preserved_streaming(gateway_env):
    raw_key = "tmt_cafebabe_stream_tool_call_key"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="orders", raw_key=raw_key, default_provider="gemini")

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={
            "model": "gemini-3.5-flash-lite",
            "messages": [{"role": "user", "content": "Check ORD-7"}],
            "stream": True,
            "tools": [{"type": "function", "function": {"name": "get_order_status"}}],
        },
    )
    assert resp.status_code == 200
    events = [line[6:] for line in resp.text.splitlines() if line.startswith("data: ")]
    assert events[-1] == "[DONE]"
    first_chunk = json.loads(events[0])
    tc_delta = first_chunk["choices"][0]["delta"]["tool_calls"][0]
    assert tc_delta["index"] == 0
    assert tc_delta["function"]["name"] == "get_order_status"


async def test_unsupported_model_returns_400(gateway_env):
    raw_key = "tmt_feedface_bad_model_key"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="growth", raw_key=raw_key)

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "unknown-model-xyz", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unsupported_model"
