"""Redis-backed distributed sliding-window RPM rate limiter per API key (M3).

Uses a single atomic Redis Lua script against a Sorted Set (``tomato:rl:{api_key_id}``)
so concurrent requests across multiple gateway replicas cannot exceed ``limit``.

Fail-open guarantee:
If Redis is temporarily unreachable, requests are allowed with a warning log rather
than failing all traffic.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger(__name__)

# Atomic sliding-window log rate limiter (all timestamps in milliseconds).
# KEYS[1] = sorted set key
# ARGV[1] = now_ms
# ARGV[2] = window_ms
# ARGV[3] = limit
# ARGV[4] = unique member id
# Returns: {allowed (1|0), remaining, reset_ms}
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local window_start = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', window_start)
local current = redis.call('ZCARD', key)

if current < limit then
    redis.call('ZADD', key, now_ms, member)
    redis.call('PEXPIRE', key, window_ms + 1000)
    return {1, limit - current - 1, window_ms}
end

local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local retry_ms = window_ms
if #oldest >= 2 then
    retry_ms = math.max(1000, math.ceil(tonumber(oldest[2]) + window_ms - now_ms))
end
return {0, 0, retry_ms}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int
    redis_available: bool = True
    service_unavailable: bool = False


class SlidingWindowRateLimiter:
    """Distributed sliding-window requests-per-minute limiter keyed by API key ID.

    ``fail_mode`` controls behavior when Redis is unreachable:
    - ``"open"`` (default): allow requests with a warning log to maximize availability.
    - ``"closed"``: reject with ``service_unavailable=True`` (mapped to HTTP 503,
      never misreported as HTTP 429 rate_limit_exceeded).
    """

    def __init__(
        self,
        redis_client: Any | None,
        *,
        enabled: bool = True,
        window_seconds: int = 60,
        key_prefix: str = "tomato:rl",
        fail_mode: Literal["open", "closed"] = "open",
        unavailable_retry_after_seconds: int = 5,
    ) -> None:
        self._redis = redis_client
        self.enabled = enabled
        self.window_ms = max(1, window_seconds) * 1000
        self._prefix = key_prefix.rstrip(":")
        self.fail_mode: Literal["open", "closed"] = fail_mode
        self._unavailable_retry_after = max(1, unavailable_retry_after_seconds)

    def _key(self, api_key_id: uuid.UUID) -> str:
        return f"{self._prefix}:{api_key_id}"

    async def check_and_consume(
        self,
        api_key_id: uuid.UUID,
        *,
        rpm_limit: int,
    ) -> RateLimitResult:
        limit = max(1, rpm_limit)
        if not self.enabled or self._redis is None:
            return RateLimitResult(
                allowed=True,
                limit=limit,
                remaining=limit,
                retry_after_seconds=0,
                redis_available=self._redis is not None,
            )

        now_ms = int(time.time() * 1000)
        member = f"{now_ms}:{uuid.uuid4().hex}"
        key = self._key(api_key_id)

        try:
            res = await self._redis.eval(
                _SLIDING_WINDOW_LUA,
                1,
                key,
                str(now_ms),
                str(self.window_ms),
                str(limit),
                member,
            )
            allowed = int(res[0]) == 1
            remaining = max(0, int(res[1]))
            retry_ms = max(0, int(res[2]))
            retry_after = 0 if allowed else max(1, math.ceil(retry_ms / 1000.0))
            return RateLimitResult(
                allowed=allowed,
                limit=limit,
                remaining=remaining,
                retry_after_seconds=retry_after,
            )
        except Exception as exc:
            if self.fail_mode == "closed":
                logger.error(
                    "Rate limiter Redis error key=%s error=%s (fail_mode=closed -> 503).",
                    api_key_id,
                    type(exc).__name__,
                )
                return RateLimitResult(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    retry_after_seconds=self._unavailable_retry_after,
                    redis_available=False,
                    service_unavailable=True,
                )
            logger.warning(
                "Rate limiter Redis error key=%s error=%s (fail_mode=open).",
                api_key_id,
                type(exc).__name__,
            )
            return RateLimitResult(
                allowed=True,
                limit=limit,
                remaining=limit,
                retry_after_seconds=0,
                redis_available=False,
                service_unavailable=False,
            )
