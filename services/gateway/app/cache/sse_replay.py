"""Safe SSE replay formatter for completed, eligible semantic cache hits (M4)."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any


def can_replay_as_sse(cached_response: dict[str, Any]) -> bool:
    """Only replay a complete text chat.completion response without tool calls."""
    choices = cached_response.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return False
    msg = choices[0].get("message") or {}
    if msg.get("tool_calls"):
        return False
    content = msg.get("content")
    return isinstance(content, str) and len(content) > 0


async def replay_cached_response_as_sse(
    cached_response: dict[str, Any],
) -> AsyncIterator[str]:
    """Emit a cached completion as OpenAI-compatible SSE chunks ending with [DONE]."""
    choice = cached_response["choices"][0]
    content = choice["message"]["content"]
    finish_reason = choice.get("finish_reason") or "stop"
    resp_id = cached_response.get("id") or "chatcmpl-cached"
    created = int(cached_response.get("created") or time.time())
    model = cached_response.get("model") or "cached"

    first_chunk = {
        "id": resp_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}
        ],
    }
    final_chunk = {
        "id": resp_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
    }
    yield f"data: {json.dumps(first_chunk, separators=(',', ':'))}\n\n"
    yield f"data: {json.dumps(final_chunk, separators=(',', ':'))}\n\n"
    yield "data: [DONE]\n\n"
