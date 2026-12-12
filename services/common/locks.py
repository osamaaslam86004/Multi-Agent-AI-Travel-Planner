"""
Bounded asyncio lock manager to prevent unbounded memory growth from dynamic lock keys.
"""

import asyncio


class BoundedLockManager:
    """Manages a bounded dict of asyncio.Lock objects with eviction of unlocked keys."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def get_lock(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                for k, lock in list(self._locks.items()):
                    if not lock.locked():
                        del self._locks[k]
                        break
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    def lock(self, key: str) -> asyncio.Lock:
        return self.get_lock(key)
