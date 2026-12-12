"""
Bounded Async Lock Manager for Cache Stampede Protection (P5-B08).
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager


class BoundedLockManager:
    """
    In-memory async key-based lock manager with bounded cardinality limit to prevent memory leaks.
    """

    def __init__(self, max_locks: int = 1000) -> None:
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()

    def _cleanup_unlocked(self) -> None:
        if len(self._locks) > self.max_locks:
            to_remove = [k for k, lock in self._locks.items() if not lock.locked()]
            for k in to_remove:
                if len(self._locks) <= self.max_locks:
                    break
                del self._locks[k]

    def active_locks(self) -> int:
        return len(self._locks)

    async def acquire(self, key: str) -> asyncio.Lock:
        async with self._global_lock:
            if key not in self._locks:
                if len(self._locks) >= self.max_locks:
                    self._cleanup_unlocked()
                self._locks[key] = asyncio.Lock()
            lock = self._locks[key]
        await lock.acquire()
        return lock

    async def release(self, key: str) -> None:
        async with self._global_lock:
            if key in self._locks:
                lock = self._locks[key]
                if lock.locked():
                    lock.release()
                if not lock.locked() and len(self._locks) > self.max_locks:
                    del self._locks[key]

    @asynccontextmanager
    async def lock(self, key: str) -> AsyncGenerator[asyncio.Lock, None]:
        lock = await self.acquire(key)
        try:
            yield lock
        finally:
            await self.release(key)
