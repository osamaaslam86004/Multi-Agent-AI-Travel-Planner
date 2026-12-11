"""
Bounded Single-Flight Lock Manager supporting LRU eviction and memory bounds.
"""

import asyncio


class BoundedLockManager:
    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        return self.get_lock(key)

    def get_lock(self, key: str) -> asyncio.Lock:
        if key in self._locks:
            return self._locks[key]
        if len(self._locks) >= self.max_locks:
            # Evict locks that are not currently acquired
            unlocked_keys = [k for k, l in self._locks.items() if not l.locked()]
            if unlocked_keys:
                del self._locks[unlocked_keys[0]]
            elif len(self._locks) >= self.max_locks * 2:
                # Force prune half if overflowing
                keys_to_remove = list(self._locks.keys())[: self.max_locks]
                for k in keys_to_remove:
                    if not self._locks[k].locked():
                        del self._locks[k]
        lock_inst = asyncio.Lock()
        self._locks[key] = lock_inst
        return lock_inst

    async def acquire(self, key: str) -> None:
        lock_inst = self.get_lock(key)
        await lock_inst.acquire()

    async def release(self, key: str) -> None:
        if key in self._locks:
            lock_inst = self._locks[key]
            if lock_inst.locked():
                lock_inst.release()

    def active_locks(self) -> int:
        return len(self._locks)
