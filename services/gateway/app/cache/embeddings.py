"""Configurable embedding generation service for M4 semantic caching.

Uses an OpenAI-compatible AsyncOpenAI embeddings client so OpenAI, Gemini's
OpenAI-compatible endpoint, or any self-hosted embedding server can be plugged in
strictly through environment variables (never hardcoded credentials).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from openai import AsyncOpenAI

logger = logging.getLogger(__name__)


class EmbeddingError(Exception):
    """Raised when embedding generation fails or is unconfigured."""


@dataclass(frozen=True)
class EmbeddingResult:
    vector: list[float]
    model: str
    dimensions: int


def normalize_vector(vec: list[float]) -> list[float]:
    """L2-normalize a vector for stable cosine similarity comparisons."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return vec
    return [x / norm for x in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute exact cosine similarity between two equal-length float vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


class EmbeddingService:
    """Generates normalized vector embeddings via an OpenAI-compatible API."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = "text-embedding-3-small",
        base_url: str = "https://api.openai.com/v1",
        dimensions: int = 1536,
        timeout_seconds: float = 10.0,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self.dimensions = max(1, dimensions)
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key) or self._client is not None

    def _get_client(self) -> AsyncOpenAI:
        if not self.is_configured:
            raise EmbeddingError("Embedding provider is not configured with an API key.")
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                timeout=self._timeout_seconds,
                max_retries=1,
            )
        return self._client

    async def embed(self, text: str) -> EmbeddingResult:
        """Generate an L2-normalized embedding vector for ``text``."""
        if not text or not text.strip():
            raise EmbeddingError("Cannot embed empty text.")
        client = self._get_client()
        kwargs: dict[str, object] = {"model": self.model, "input": text.strip()}
        # Only forward dimensions when caller explicitly targets OpenAI v3-compatible models.
        if self.dimensions and "text-embedding-3" in self.model:
            kwargs["dimensions"] = self.dimensions
        try:
            response = await client.embeddings.create(**kwargs)  # type: ignore[arg-type]
            raw_vec = list(response.data[0].embedding)
        except Exception as exc:
            logger.warning("Embedding generation failed model=%s error=%s", self.model, type(exc).__name__)
            raise EmbeddingError(f"Embedding generation failed: {type(exc).__name__}") from exc

        if not raw_vec:
            raise EmbeddingError("Embedding provider returned an empty vector.")

        if len(raw_vec) != self.dimensions:
            raise EmbeddingError(
                f"Embedding dimension mismatch: expected {self.dimensions}, got {len(raw_vec)}."
            )

        return EmbeddingResult(
            vector=normalize_vector([float(x) for x in raw_vec]),
            model=self.model,
            dimensions=len(raw_vec),
        )

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            await self._client.close()
