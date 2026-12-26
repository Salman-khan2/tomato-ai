"""Async Redis client wrapper and readiness check."""

from __future__ import annotations

import redis.asyncio as redis

from app.core.config import Settings


class RedisManager:
    """Owns the async Redis connection pool."""

    def __init__(self, settings: Settings) -> None:
        self.client: redis.Redis = redis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=settings.redis_timeout_seconds,
            socket_timeout=settings.redis_timeout_seconds,
        )

    async def check_health(self) -> tuple[bool, str]:
        try:
            pong = await self.client.ping()
            return (True, "ok") if pong else (False, "redis_unexpected_ping_response")
        except Exception as exc:
            return False, f"redis_unavailable: {type(exc).__name__}"

    async def close(self) -> None:
        await self.client.aclose()
