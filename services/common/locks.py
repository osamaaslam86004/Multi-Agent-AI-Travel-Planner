import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager


class BoundedLockManager:
    """Manages an in-memory map of asyncio locks bounded by maximum capacity."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()

    def active_locks(self) -> int:
        return len(self._locks)

    async def acquire(self, key: str) -> None:
        async with self._global_lock:
            if key not in self._locks:
                if len(self._locks) >= self.max_locks:
                    unlocked_keys = [
                        k for k, lock in self._locks.items() if not lock.locked()
                    ]
                    evict_count = len(self._locks) - self.max_locks + 1
                    for k in unlocked_keys[: max(1, evict_count)]:
                        del self._locks[k]
                self._locks[key] = asyncio.Lock()
            target_lock = self._locks[key]
        await target_lock.acquire()

    async def release(self, key: str) -> None:
        async with self._global_lock:
            if key in self._locks:
                target_lock = self._locks[key]
                if target_lock.locked():
                    target_lock.release()

    @asynccontextmanager
    async def lock(self, key: str) -> AsyncGenerator[None, None]:
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)
