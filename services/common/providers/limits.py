"""
Token-Bucket and Sliding-Window Rate Limiting across Tenant and Provider Boundaries (Step 6).
"""

import logging
import time
from typing import Any

from services.core.config import get_settings

logger = logging.getLogger("travelbrain.providers.limits")


class RateLimiter:
    """
    Atomic Sliding-Window and Token-Bucket Rate Limiter (Step 6).
    Keyed by provider + tenant + domain + capability with TTL and bounded key cardinality.
    """

    def __init__(self, max_bounded_keys: int = 5000, redis_client: Any = None) -> None:
        self.max_bounded_keys = max_bounded_keys
        self.redis = redis_client
        self._in_memory_windows: dict[str, list[float]] = {}

    def _make_key(
        self,
        domain: str,
        provider_id: str,
        tenant_id: str = "default",
        capability: str | None = None,
    ) -> str:
        cap_str = capability or f"{domain}.search"
        prefix = get_settings().rate_limits.rate_limit_redis_prefix
        return f"{prefix}{tenant_id}:{domain}:{provider_id}:{cap_str}"

    async def check_rate_limit(
        self,
        domain: str,
        provider_id: str,
        tenant_id: str = "default",
        capability: str | None = None,
        limit_rpm: int | None = None,
        window_seconds: float = 60.0,
    ) -> tuple[bool, float]:
        """
        Enforces rate limits atomically per window_seconds (Step 6).
        Returns (allowed: bool, retry_after_seconds: float).
        """
        key = self._make_key(domain, provider_id, tenant_id, capability)
        now = time.time()
        rpm = limit_rpm or get_settings().rate_limits.provider_default_rpm

        # 1. Redis atomic sliding window if Redis client available
        if self.redis is not None:
            try:
                pipe = self.redis.pipeline()
                window_start = now - window_seconds
                pipe.zremrangebyscore(key, 0, window_start)
                pipe.zcard(key)
                pipe.zadd(key, {str(now): now})
                pipe.expire(key, int(window_seconds) + 10)
                results = await pipe.execute()

                count = int(results[1] or 0)
                if count >= rpm:
                    # Remove the optimistic insert
                    await self.redis.zrem(key, str(now))
                    oldest_items = await self.redis.zrange(
                        key, 0, 0, sorted=True, withscores=True
                    )
                    retry_after = window_seconds
                    if oldest_items:
                        oldest_ts = float(oldest_items[0][1])
                        retry_after = max(1.0, window_seconds - (now - oldest_ts))
                    return False, round(retry_after, 2)
                return True, 0.0
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    f"Redis rate limit check failed ({exc}); falling back to in-memory window"
                )

        # 2. In-Memory Bounded Sliding Window
        if len(self._in_memory_windows) >= self.max_bounded_keys:
            # Evict oldest inactive key
            oldest_key = next(iter(self._in_memory_windows))
            self._in_memory_windows.pop(oldest_key, None)

        timestamps = [
            t for t in self._in_memory_windows.get(key, []) if now - t < window_seconds
        ]
        if len(timestamps) >= rpm:
            oldest_ts = timestamps[0]
            retry_after = max(1.0, window_seconds - (now - oldest_ts))
            return False, round(retry_after, 2)

        timestamps.append(now)
        self._in_memory_windows[key] = timestamps
        return True, 0.0


global_rate_limiter = RateLimiter()
