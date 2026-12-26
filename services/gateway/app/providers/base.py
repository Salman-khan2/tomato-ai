"""Abstract provider interface and normalized errors for LLM adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any


class ProviderError(Exception):
    """Base error raised by LLM provider adapters (safe for client exposure)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 502,
        error_type: str = "provider_error",
        code: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.status_code = status_code
        self.error_type = error_type
        self.code = code
        self.retry_after_seconds = retry_after_seconds


class ProviderNotConfiguredError(ProviderError):
    def __init__(self, provider: str) -> None:
        super().__init__(
            f"Provider '{provider}' is not configured with an API key.",
            provider=provider,
            status_code=503,
            error_type="service_unavailable",
            code="provider_not_configured",
        )


class ProviderTimeoutError(ProviderError):
    def __init__(self, provider: str) -> None:
        super().__init__(
            f"Upstream provider '{provider}' timed out.",
            provider=provider,
            status_code=504,
            error_type="timeout_error",
            code="provider_timeout",
        )


class ProviderRateLimitError(ProviderError):
    def __init__(self, provider: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(
            f"Upstream provider '{provider}' rate limit exceeded.",
            provider=provider,
            status_code=429,
            error_type="rate_limit_error",
            code="provider_rate_limited",
            retry_after_seconds=retry_after_seconds,
        )


class ProviderAuthenticationError(ProviderError):
    def __init__(self, provider: str) -> None:
        super().__init__(
            f"Upstream authentication failed for provider '{provider}'.",
            provider=provider,
            status_code=502,
            error_type="provider_auth_error",
            code="provider_auth_failed",
        )


class ProviderUpstreamError(ProviderError):
    def __init__(self, provider: str, message: str | None = None, status_code: int = 502) -> None:
        super().__init__(
            message or f"Upstream provider '{provider}' returned an error.",
            provider=provider,
            status_code=status_code,
            error_type="upstream_error",
            code="provider_upstream_error",
        )


class LLMProvider(ABC):
    """Modular adapter interface implemented by every LLM provider."""

    name: str
    default_model: str

    @property
    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if credentials are present for making real requests."""

    @abstractmethod
    def supports_model(self, model: str) -> bool:
        """Return True if this provider owns the requested model identifier."""

    @abstractmethod
    async def chat_completion(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a non-streaming chat completion and return an OpenAI-compatible dict."""

    @abstractmethod
    def stream_chat_completion(
        self,
        payload: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield OpenAI-compatible chat.completion.chunk dicts for SSE streaming."""

    async def close(self) -> None:
        """Release any underlying HTTP client resources."""
        return None
