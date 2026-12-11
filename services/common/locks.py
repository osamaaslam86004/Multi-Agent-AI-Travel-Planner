import asyncio


class BoundedLockManager:
    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                # Evict oldest unused
                keys = list(self._locks.keys())
                for k in keys:
                    if not self._locks[k].locked():
                        del self._locks[k]
                        break
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def acquire(self, key: str) -> asyncio.Lock:
        lk = self.lock(key)
        await lk.acquire()
        return lk

    async def release(self, key: str) -> None:
        if key in self._locks:
            if self._locks[key].locked():
                self._locks[key].release()

    def active_locks(self) -> int:
        return len(self._locks)
