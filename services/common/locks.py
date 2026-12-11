import asyncio
from contextlib import asynccontextmanager


class BoundedLockManager:
    def __init__(self, max_locks: int = 1000) -> None:
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def active_locks(self) -> int:
        return len(self._locks)

    def _evict_if_needed(self) -> None:
        if len(self._locks) >= self.max_locks:
            for k, l in list(self._locks.items()):
                if not l.locked():
                    del self._locks[k]
                    if len(self._locks) < self.max_locks:
                        break

    async def acquire(self, key: str) -> None:
        if key not in self._locks:
            self._evict_if_needed()
            self._locks[key] = asyncio.Lock()
        await self._locks[key].acquire()

    async def release(self, key: str) -> None:
        if key in self._locks:
            lock_obj = self._locks[key]
            if lock_obj.locked():
                lock_obj.release()
            if not lock_obj.locked() and len(self._locks) > self.max_locks:
                self._locks.pop(key, None)

    @asynccontextmanager
    async def lock(self, key: str):
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)
