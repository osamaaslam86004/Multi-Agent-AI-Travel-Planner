"""
Bounded Lock Manager to prevent unbounded key-based lock allocation in memory.
"""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class BoundedLockManager:
    """
    Manages named asyncio locks bounded by a maximum capacity to prevent memory leaks.
    Uses LRU eviction for unlocked locks when max_locks is reached.
    """

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        self._guard = asyncio.Lock()

    def active_locks(self) -> int:
        return len(self._locks)

    async def acquire(self, key: str) -> None:
        async with self._guard:
            if key in self._locks:
                self._locks.move_to_end(key)
                l = self._locks[key]
            else:
                if len(self._locks) >= self.max_locks:
                    for k, v in list(self._locks.items()):
                        if not v.locked():
                            del self._locks[k]
                            break
                l = asyncio.Lock()
                self._locks[key] = l
        await l.acquire()

    async def release(self, key: str) -> None:
        async with self._guard:
            if key in self._locks:
                l = self._locks[key]
                if l.locked():
                    l.release()
                if not l.locked() and len(self._locks) > self.max_locks:
                    del self._locks[key]

    @asynccontextmanager
    async def lock(self, key: str) -> AsyncIterator[None]:
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)
