"""Google Gemini provider adapter via Gemini's OpenAI-compatible API endpoint.

Known Gemini OpenAI-compatibility limitations (documented for M1):
1. Gemini streaming chunks may omit ``usage`` unless explicitly requested/supported.
2. Some Gemini models differ from OpenAI on ``tool_choice`` options (e.g. strict JSON
   schema modes) and may omit ``index`` on streamed ``tool_calls`` deltas; this adapter
   normalizes missing ``index`` values to preserve OpenAI-compatible chunk structures.
3. Passing ``temperature`` > 2.0 or unsupported OpenAI-specific parameters is rejected
   upstream; only standard chat completion parameters are forwarded.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI

from app.providers.base import LLMProvider, ProviderNotConfiguredError
from app.providers.openai_provider import (
    _build_request_kwargs,
    _normalize_sdk_response,
    map_openai_exception,
)


def _normalize_gemini_chunk(chunk: dict[str, Any]) -> dict[str, Any]:
    """Ensure Gemini SSE chunks conform strictly to OpenAI-compatible structure."""
    chunk.setdefault("object", "chat.completion.chunk")
    choices = chunk.get("choices") or []
    for choice in choices:
        delta = choice.get("delta") or {}
        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            for idx, tool_call in enumerate(tool_calls):
                if isinstance(tool_call, dict) and "index" not in tool_call:
                    tool_call["index"] = idx
    return chunk


def _normalize_gemini_response(response: dict[str, Any]) -> dict[str, Any]:
    """Ensure non-streaming Gemini responses conform to OpenAI-compatible structure."""
    response.setdefault("object", "chat.completion")
    choices = response.get("choices") or []
    for idx, choice in enumerate(choices):
        choice.setdefault("index", idx)
        message = choice.get("message") or {}
        message.setdefault("role", "assistant")
        tool_calls = message.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if isinstance(tc, dict):
                    tc.setdefault("type", "function")
    return response


class GeminiProvider(LLMProvider):
    """Adapter for Google Gemini using its OpenAI-compatible endpoint."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None,
        default_model: str = "gemini-3.5-flash-lite",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/",
        timeout_seconds: float = 60.0,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._api_key = api_key
        self.default_model = default_model
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key) or self._client is not None

    def supports_model(self, model: str) -> bool:
        normalized = model.strip().lower()
        return (
            normalized == self.default_model.lower()
            or normalized.startswith("gemini/")
            or normalized.startswith("gemini-")
            or normalized.startswith("models/gemini-")
        )

    def _get_client(self) -> AsyncOpenAI:
        if not self.is_configured:
            raise ProviderNotConfiguredError(self.name)
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                max_retries=1,
            )
        return self._client

    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        client = self._get_client()
        kwargs = _build_request_kwargs(payload, stream=False)
        try:
            response = await client.chat.completions.create(**kwargs)
            return _normalize_gemini_response(_normalize_sdk_response(response))
        except Exception as exc:
            raise map_openai_exception(self.name, exc) from exc

    async def stream_chat_completion(
        self, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        client = self._get_client()
        kwargs = _build_request_kwargs(payload, stream=True)
        try:
            stream = await client.chat.completions.create(**kwargs)
            async for chunk in stream:
                yield _normalize_gemini_chunk(_normalize_sdk_response(chunk))
        except Exception as exc:
            raise map_openai_exception(self.name, exc) from exc

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()
