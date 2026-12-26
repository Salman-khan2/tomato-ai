"""Token estimation and provider-reported usage extraction (M3).

Never silently reports estimated tokens as actual provider usage.
Every accounting record explicitly tags ``usage_source``:
- ``"provider"``: actual usage returned by the upstream LLM API
- ``"estimated"``: character-based fallback estimate (when provider omits usage)
- ``"unavailable"``: no usage could be determined (e.g. failed request)
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    usage_source: str  # "provider" | "estimated" | "unavailable"


def estimate_text_tokens(text: str) -> int:
    """Conservative ~4 chars/token heuristic strictly for pre-flight budget estimation."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def estimate_prompt_tokens(payload: dict[str, Any]) -> int:
    """Estimate input tokens from OpenAI-compatible messages and optional tool schemas."""
    total_chars = 0
    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            total_chars += len(json.dumps(content, separators=(",", ":")))
        # Per-message role/framing overhead (~16 chars ≈ 4 tokens).
        total_chars += 16
        if msg.get("tool_calls"):
            total_chars += len(json.dumps(msg["tool_calls"], separators=(",", ":")))

    if payload.get("tools"):
        total_chars += len(json.dumps(payload["tools"], separators=(",", ":")))

    return max(1, math.ceil(total_chars / 4))


def estimate_request_tokens(
    payload: dict[str, Any],
    *,
    default_completion_reserve: int = 512,
) -> tuple[int, int]:
    """Return conservative (estimated_input_tokens, reserved_output_tokens)."""
    est_input = estimate_prompt_tokens(payload)
    max_tokens = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        est_output = max_tokens
    else:
        est_output = max(1, default_completion_reserve)
    return est_input, est_output


def extract_provider_usage(response_or_chunk: dict[str, Any] | None) -> TokenUsage | None:
    """Extract actual provider-reported usage dict if present and non-empty."""
    if not isinstance(response_or_chunk, dict):
        return None
    usage = response_or_chunk.get("usage")
    if not isinstance(usage, dict):
        return None

    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    if prompt is None and completion is None and total is None:
        return None

    in_tok = max(0, int(prompt or 0))
    out_tok = max(0, int(completion or 0))
    tot_tok = max(in_tok + out_tok, int(total or 0))
    return TokenUsage(
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=tot_tok,
        usage_source="provider",
    )


def build_estimated_stream_usage(
    payload: dict[str, Any],
    emitted_text: str,
) -> TokenUsage:
    """Fallback estimate strictly tagged usage_source='estimated' when stream omits usage."""
    in_tok = estimate_prompt_tokens(payload)
    out_tok = estimate_text_tokens(emitted_text)
    return TokenUsage(
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=in_tok + out_tok,
        usage_source="estimated",
    )
