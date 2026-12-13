"""
Bounded Lock Manager for Cache Stampede Protection (Phase 5).
Provides bounded key-based asyncio Lock instances for concurrency control across domain providers.
"""

import asyncio


class BoundedLockManager:
    """Bounded key-based Lock manager enforcing maximum active lock instance bounds."""

    def __init__(self, max_locks: int = 1000) -> None:
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        """Returns or creates an asyncio.Lock for the specified cache key."""
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                # Evict oldest lock entry to maintain strict bound
                oldest_key = next(iter(self._locks))
                del self._locks[oldest_key]
            self._locks[key] = asyncio.Lock()
        return self._locks[key]
