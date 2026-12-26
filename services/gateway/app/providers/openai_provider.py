"""OpenAI provider adapter using the official AsyncOpenAI SDK."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import openai
from openai import AsyncOpenAI

from app.core.logging import redact_sensitive_text
from app.providers.base import (
    LLMProvider,
    ProviderAuthenticationError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUpstreamError,
)


def _normalize_sdk_response(obj: Any) -> dict[str, Any]:
    """Convert an OpenAI SDK Pydantic object or dict to a plain JSON-serializable dict."""
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return dict(obj)


_MAX_COMPLETION_TOKENS_PREFIXES = (
    "gpt-5",
    "o1",
    "o3",
    "o4",
)


def _uses_max_completion_tokens(model: str | None) -> bool:
    """OpenAI GPT-5 and o-series reasoning models reject max_tokens and require max_completion_tokens."""
    if not model:
        return False
    normalized = model.strip().lower()
    if normalized.startswith("openai/"):
        normalized = normalized[len("openai/") :]
    return normalized.startswith(_MAX_COMPLETION_TOKENS_PREFIXES)


def _build_request_kwargs(payload: dict[str, Any], *, stream: bool) -> dict[str, Any]:
    """Extract supported OpenAI Chat Completions parameters safely."""
    allowed_keys = (
        "model",
        "messages",
        "temperature",
        "max_tokens",
        "max_completion_tokens",
        "tools",
        "tool_choice",
        "top_p",
        "stop",
    )
    kwargs = {k: payload[k] for k in allowed_keys if k in payload and payload[k] is not None}
    if _uses_max_completion_tokens(kwargs.get("model")) and "max_tokens" in kwargs:
        legacy_limit = kwargs.pop("max_tokens")
        kwargs.setdefault("max_completion_tokens", legacy_limit)
    kwargs["stream"] = stream
    return kwargs


def _parse_retry_after(exc: Exception) -> float | None:
    """Extract numeric Retry-After header (seconds) from an OpenAI SDK error if present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
        return value if value >= 0 else None
    except ValueError:
        return None


def map_openai_exception(provider_name: str, exc: Exception) -> Exception:
    """Translate OpenAI SDK errors into sanitized ProviderError subclasses."""
    if isinstance(exc, openai.APITimeoutError):
        return ProviderTimeoutError(provider_name)
    if isinstance(exc, openai.RateLimitError):
        return ProviderRateLimitError(
            provider_name,
            retry_after_seconds=_parse_retry_after(exc),
        )
    if isinstance(exc, openai.AuthenticationError):
        return ProviderAuthenticationError(provider_name)
    if isinstance(exc, openai.BadRequestError):
        safe_msg = redact_sensitive_text(str(exc.message if hasattr(exc, "message") else exc))
        return ProviderUpstreamError(
            provider_name,
            message=f"Provider '{provider_name}' rejected the request: {safe_msg[:240]}",
            status_code=400,
        )
    if isinstance(exc, openai.APIStatusError):
        status = getattr(exc, "status_code", 502)
        mapped = 502 if status >= 500 else status
        return ProviderUpstreamError(
            provider_name,
            message=f"Provider '{provider_name}' returned HTTP {status}.",
            status_code=mapped,
        )
    if isinstance(exc, openai.APIConnectionError):
        return ProviderUpstreamError(
            provider_name,
            message=f"Could not connect to provider '{provider_name}'.",
            status_code=502,
        )
    return ProviderUpstreamError(provider_name)


class OpenAIProvider(LLMProvider):
    """Adapter for OpenAI Chat Completions API."""

    name = "openai"

    def __init__(
        self,
        *,
        api_key: str | None,
        default_model: str = "gpt-5.4-mini",
        base_url: str = "https://api.openai.com/v1",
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
            or normalized.startswith("openai/")
            or normalized.startswith("gpt-")
            or normalized.startswith(("o1", "o3", "o4"))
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
            return _normalize_sdk_response(response)
        except Exception as exc:
            raise map_openai_exception(self.name, exc) from exc

    async def stream_chat_completion(
        self, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        client = self._get_client()
        kwargs = _build_request_kwargs(payload, stream=True)
        # Request actual provider usage in the final SSE chunk when supported by OpenAI.
        kwargs.setdefault("stream_options", {"include_usage": True})
        try:
            stream = await client.chat.completions.create(**kwargs)
            async for chunk in stream:
                yield _normalize_sdk_response(chunk)
        except Exception as exc:
            raise map_openai_exception(self.name, exc) from exc

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()
