import asyncio
from contextlib import asynccontextmanager


class BoundedLockManager:
    """Bounded in-memory lock manager for cache stampede prevention and concurrency control."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()

    def active_locks(self) -> int:
        return len(self._locks)

    async def _get_or_create_lock(self, key: str) -> asyncio.Lock:
        async with self._global_lock:
            if key in self._locks:
                return self._locks[key]
            if len(self._locks) >= self.max_locks:
                # Evict unlocked locks first
                unlocked_keys = [k for k, l in self._locks.items() if not l.locked()]
                for k in unlocked_keys:
                    del self._locks[k]
                    if len(self._locks) < self.max_locks:
                        break
            lock = asyncio.Lock()
            self._locks[key] = lock
            return lock

    async def acquire(self, key: str) -> None:
        lock = await self._get_or_create_lock(key)
        await lock.acquire()

    async def release(self, key: str) -> None:
        async with self._global_lock:
            if key in self._locks:
                lock = self._locks[key]
                if lock.locked():
                    lock.release()

    @asynccontextmanager
    async def lock(self, key: str):
        lock = await self._get_or_create_lock(key)
        async with lock:
            yield
