"""
Bounded in-memory lock manager for concurrency control and cache stampede protection.
Enforces maximum active lock bounds to prevent memory leaks under high key cardinality.
"""

import asyncio
from contextlib import asynccontextmanager


class BoundedLockManager:
    """Manages asyncio Locks keyed by string identifier with a capacity bound."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()

    async def acquire(self, key: str) -> asyncio.Lock:
        async with self._global_lock:
            if key not in self._locks:
                # Enforce bound: remove unlocked items if exceeding max_locks
                if len(self._locks) >= self.max_locks:
                    to_remove = [k for k, l in self._locks.items() if not l.locked()]
                    for k in to_remove[: len(self._locks) - self.max_locks + 1]:
                        del self._locks[k]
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
    async def lock(self, key: str):
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)

    def active_locks(self) -> int:
        return len(self._locks)
