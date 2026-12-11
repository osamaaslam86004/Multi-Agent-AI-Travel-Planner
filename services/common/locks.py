import asyncio


class BoundedLockManager:
    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                # Evict first key if full
                first_key = next(iter(self._locks))
                del self._locks[first_key]
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def acquire(self, key: str) -> None:
        await self.lock(key).acquire()

    async def release(self, key: str) -> None:
        l = self._locks.get(key)
        if l and l.locked():
            l.release()

    def active_locks(self) -> int:
        return len(self._locks)
