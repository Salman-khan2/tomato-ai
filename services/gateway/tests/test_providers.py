"""Unit tests for OpenAI and Gemini provider adapters."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

from app.providers.base import (
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.providers.gemini_provider import GeminiProvider
from app.providers.openai_provider import OpenAIProvider


class _FakeAsyncCompletions:
    def __init__(self, response=None, stream_chunks=None, error=None) -> None:
        self._response = response
        self._stream_chunks = stream_chunks or []
        self._error = error
        self.last_kwargs = None

    async def create(self, **kwargs):
        self.last_kwargs = kwargs
        if self._error is not None:
            raise self._error
        if kwargs.get("stream"):
            async def _gen():
                for chunk in self._stream_chunks:
                    yield chunk
            return _gen()
        return self._response


def _make_fake_client(completions: _FakeAsyncCompletions):
    return SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
        close=AsyncMock(),
    )


async def test_openai_provider_non_streaming():
    expected = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-5.4-mini",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
    }
    completions = _FakeAsyncCompletions(response=expected)
    provider = OpenAIProvider(api_key="test", client=_make_fake_client(completions))
    result = await provider.chat_completion(
        {"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.5}
    )
    assert result["choices"][0]["message"]["content"] == "ok"
    assert completions.last_kwargs["stream"] is False
    assert completions.last_kwargs["temperature"] == 0.5


async def test_openai_provider_maps_max_tokens_for_gpt5_and_preserves_tools_and_streaming():
    expected = {
        "id": "chatcmpl-gpt5",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-5.4-mini",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    }
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    completions = _FakeAsyncCompletions(response=expected)
    provider = OpenAIProvider(api_key="test", client=_make_fake_client(completions))

    # Legacy max_tokens is translated to max_completion_tokens for gpt-5.4-mini.
    await provider.chat_completion(
        {
            "model": "gpt-5.4-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 256,
            "temperature": 0.2,
            "tools": tools,
            "tool_choice": "auto",
        }
    )
    assert "max_tokens" not in completions.last_kwargs
    assert completions.last_kwargs["max_completion_tokens"] == 256
    assert completions.last_kwargs["temperature"] == 0.2
    assert completions.last_kwargs["tools"] == tools
    assert completions.last_kwargs["tool_choice"] == "auto"

    # Explicit max_completion_tokens takes precedence and openai/ prefix is handled.
    await provider.chat_completion(
        {
            "model": "openai/gpt-5.4-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 128,
            "max_completion_tokens": 512,
        }
    )
    assert "max_tokens" not in completions.last_kwargs
    assert completions.last_kwargs["max_completion_tokens"] == 512

    # Streaming requests translate max_tokens and enable usage reporting.
    stream_chunk = {
        "id": "chatcmpl-s1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-5.4-mini",
        "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}],
    }
    stream_completions = _FakeAsyncCompletions(stream_chunks=[stream_chunk])
    stream_provider = OpenAIProvider(api_key="test", client=_make_fake_client(stream_completions))
    chunks = [
        chunk
        async for chunk in stream_provider.stream_chat_completion(
            {"model": "gpt-5.4-mini", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
        )
    ]
    assert len(chunks) == 1
    assert "max_tokens" not in stream_completions.last_kwargs
    assert stream_completions.last_kwargs["max_completion_tokens"] == 64
    assert stream_completions.last_kwargs["stream_options"] == {"include_usage": True}


async def test_openai_provider_unconfigured_raises():
    provider = OpenAIProvider(api_key=None)
    assert provider.is_configured is False
    with pytest.raises(ProviderNotConfiguredError):
        await provider.chat_completion({"model": "gpt-5.4-mini", "messages": []})


async def test_openai_provider_maps_timeout_and_rate_limit():
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    timeout_provider = OpenAIProvider(
        api_key="test",
        client=_make_fake_client(_FakeAsyncCompletions(error=openai.APITimeoutError(req))),
    )
    with pytest.raises(ProviderTimeoutError):
        await timeout_provider.chat_completion({"model": "gpt-5.4-mini", "messages": []})

    resp = httpx.Response(429, request=req)
    rl_provider = OpenAIProvider(
        api_key="test",
        client=_make_fake_client(
            _FakeAsyncCompletions(error=openai.RateLimitError("limited", response=resp, body=None))
        ),
    )
    with pytest.raises(ProviderRateLimitError):
        await rl_provider.chat_completion({"model": "gpt-5.4-mini", "messages": []})


async def test_gemini_provider_normalizes_stream_tool_calls():
    raw_chunk = {
        "id": "gem-chunk-1",
        "created": 1,
        "model": "gemini-3.5-flash-lite",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {
                            "id": "call_g1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": "{}"},
                        }
                    ]
                },
                "finish_reason": None,
            }
        ],
    }
    completions = _FakeAsyncCompletions(stream_chunks=[raw_chunk])
    provider = GeminiProvider(api_key="test", client=_make_fake_client(completions))
    chunks = [
        chunk
        async for chunk in provider.stream_chat_completion(
            {"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}]}
        )
    ]
    assert len(chunks) == 1
    assert chunks[0]["object"] == "chat.completion.chunk"
    assert chunks[0]["choices"][0]["delta"]["tool_calls"][0]["index"] == 0


async def test_gemini_provider_non_streaming():
    raw_resp = {
        "id": "gem-1",
        "model": "gemini-3.5-flash-lite",
        "created": 1,
        "choices": [
            {
                "message": {"content": "gemini reply"},
                "finish_reason": "stop",
            }
        ],
    }
    completions = _FakeAsyncCompletions(response=raw_resp)
    provider = GeminiProvider(api_key="test", client=_make_fake_client(completions))
    result = await provider.chat_completion(
        {"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}]}
    )
    assert result["object"] == "chat.completion"
    assert result["choices"][0]["index"] == 0
    assert result["choices"][0]["message"]["role"] == "assistant"
    assert result["choices"][0]["message"]["content"] == "gemini reply"
