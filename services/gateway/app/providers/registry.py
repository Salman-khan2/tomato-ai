"""Provider registry and factory."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.base import LLMProvider
from app.providers.gemini_provider import GeminiProvider
from app.providers.openai_provider import OpenAIProvider


class ProviderRegistry:
    """Holds instantiated LLM provider adapters keyed by canonical name."""

    def __init__(self, providers: dict[str, LLMProvider]) -> None:
        self._providers = dict(providers)

    @classmethod
    def from_settings(cls, settings: Settings) -> ProviderRegistry:
        return cls(
            {
                "openai": OpenAIProvider(
                    api_key=settings.openai_api_key,
                    default_model=settings.openai_model,
                    base_url=settings.openai_base_url,
                    timeout_seconds=settings.openai_timeout_seconds,
                ),
                "gemini": GeminiProvider(
                    api_key=settings.gemini_api_key,
                    default_model=settings.gemini_model,
                    base_url=settings.gemini_base_url,
                    timeout_seconds=settings.gemini_timeout_seconds,
                ),
            }
        )

    def get(self, name: str) -> LLMProvider | None:
        return self._providers.get(name.strip().lower())

    def all(self) -> dict[str, LLMProvider]:
        return dict(self._providers)

    def status_summary(self) -> dict[str, dict[str, object]]:
        """Return safe non-secret configuration metadata for health/status endpoints."""
        return {
            name: {
                "configured": provider.is_configured,
                "default_model": provider.default_model,
            }
            for name, provider in self._providers.items()
        }

    async def close_all(self) -> None:
        for provider in self._providers.values():
            await provider.close()
