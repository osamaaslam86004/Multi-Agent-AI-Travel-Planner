"""
Bounded Asyncio Lock Manager for Cache Stampede Protection across provider services.
"""
import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator


class BoundedLockManager:
    """Bounded lock manager preventing unbounded memory growth when locking cache keys."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._ref_counts: dict[str, int] = {}
        self._global_lock = asyncio.Lock()

    def active_locks(self) -> int:
        return len(self._locks)

    async def acquire(self, key: str) -> None:
        async with self._global_lock:
            if key not in self._locks:
                if len(self._locks) >= self.max_locks:
                    # Evict locks with zero active reference count
                    unreferenced = [k for k, count in self._ref_counts.items() if count <= 0]
                    for k_evict in unreferenced[: len(self._locks) - self.max_locks + 1]:
                        self._locks.pop(k_evict, None)
                        self._ref_counts.pop(k_evict, None)
                self._locks[key] = asyncio.Lock()
                self._ref_counts[key] = 0
            self._ref_counts[key] += 1
            lock = self._locks[key]
        await lock.acquire()

    async def release(self, key: str) -> None:
        async with self._global_lock:
            if key in self._locks:
                self._locks[key].release()
                self._ref_counts[key] = max(0, self._ref_counts.pop(key, 1) - 1)
                self._ref_counts[key] = self._ref_counts.get(key, 0)
                if self._ref_counts[key] == 0 and len(self._locks) > self.max_locks:
                    self._locks.pop(key, None)
                    self._ref_counts.pop(key, None)

    @asynccontextmanager
    async def lock(self, key: str) -> AsyncGenerator[None, None]:
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)
