"""
Bounded Lock Manager with LRU Eviction and Reference Counting for Async Concurrency Control.
"""

import asyncio
from collections import OrderedDict


class BoundedLockManager:
    """Manages async Locks keyed by string with LRU eviction and reference counting."""

    def __init__(self, max_locks: int = 100):
        self.max_locks = max_locks
        self._locks: OrderedDict[str, tuple[asyncio.Lock, int]] = OrderedDict()
        self._global_lock = asyncio.Lock()

    def lock(self, key: str):
        """Async context manager wrapper for acquiring a keyed lock."""
        return _KeyedLockContext(self, key)

    async def acquire(self, key: str) -> asyncio.Lock:
        async with self._global_lock:
            if key in self._locks:
                lock_obj, ref_count = self._locks[key]
                self._locks[key] = (lock_obj, ref_count + 1)
                self._locks.move_to_end(key)
                return lock_obj

            # Evict unreferenced locks if over capacity
            if len(self._locks) >= self.max_locks:
                to_evict = [k for k, (l, ref) in self._locks.items() if ref == 0]
                for k in to_evict[: len(self._locks) - self.max_locks + 1]:
                    del self._locks[k]

            new_lock = asyncio.Lock()
            self._locks[key] = (new_lock, 1)
            return new_lock

    async def release(self, key: str) -> None:
        async with self._global_lock:
            if key in self._locks:
                lock_obj, ref_count = self._locks[key]
                new_ref = max(0, ref_count - 1)
                self._locks[key] = (lock_obj, new_ref)

    async def get_lock(self, key: str) -> asyncio.Lock:
        """Alias for acquire to support synchronous/asynchronous test assertions."""
        return await self.acquire(key)

    def active_locks(self) -> int:
        return len(self._locks)


class _KeyedLockContext:
    def __init__(self, manager: BoundedLockManager, key: str):
        self.manager = manager
        self.key = key
        self.lock_obj: asyncio.Lock | None = None

    async def __aenter__(self):
        self.lock_obj = await self.manager.acquire(self.key)
        await self.lock_obj.acquire()
        return self.lock_obj

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.lock_obj and self.lock_obj.locked():
            self.lock_obj.release()
        await self.manager.release(self.key)
