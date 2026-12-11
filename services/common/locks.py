"""
Bounded async lock manager for single-flight lookup protection.
"""

import asyncio


class BoundedLockManager:
    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                oldest_key = next(iter(self._locks))
                self._locks.pop(oldest_key, None)
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def acquire(self, key: str) -> bool:
        lk = self.lock(key)
        return await lk.acquire()

    async def release(self, key: str) -> None:
        if key in self._locks:
            try:
                self._locks[key].release()
            except RuntimeError:
                pass

    def active_locks(self) -> int:
        return len(self._locks)
