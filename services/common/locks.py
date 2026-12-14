"""
Bounded lock manager to prevent process-local lock dict memory leaks (P5-B08).
"""
import asyncio
from typing import Any

class BoundedLockManager:
    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: dict[str, asyncio.Lock] = {}
        self._ref_counts: dict[str, int] = {}

    def active_locks(self) -> int:
        return len(self._locks)

    def lock(self, key: str) -> "BoundedLockManagerContext":
        return BoundedLockManagerContext(self, key)

    async def acquire(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            if len(self._locks) >= self.max_locks:
                unlocked_keys = [k for k, l in self._locks.items() if not l.locked()]
                if unlocked_keys:
                    unlocked_keys.sort(key=lambda k: self._ref_counts.get(k, 0))
                    evict_count = len(self._locks) - self.max_locks + 1
                    for ek in unlocked_keys[:evict_count]:
                        del self._locks[ek]
                        self._ref_counts.pop(ek, None)
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
            self._ref_counts[key] = 0
        self._ref_counts[key] = self._ref_counts.get(key, 0) + 1
        lock_obj = self._locks[key]
        await lock_obj.acquire()
        return lock_obj

    async def release(self, key: str) -> None:
        if key in self._locks:
            lock_obj = self._locks[key]
            if lock_obj.locked():
                lock_obj.release()
            self._ref_counts[key] = max(0, self._ref_counts.get(key, 1) - 1)
            if not lock_obj.locked() and self._ref_counts.get(key, 0) == 0:
                if len(self._locks) > self.max_locks // 2:
                    del self._locks[key]
                    self._ref_counts.pop(key, None)

class BoundedLockManagerContext:
    def __init__(self, manager: BoundedLockManager, key: str):
        self.manager = manager
        self.key = key

    async def __aenter__(self):
        await self.manager.acquire(self.key)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.manager.release(self.key)
