"""
Bounded Lock Manager for Process-Local Single-Flight Locks with LRU Eviction (P5-B08).
"""

import asyncio
from collections import OrderedDict


class BoundedLockManager:
    """Bounded process-local lock manager preventing unbounded dictionary growth (P5-B08)."""

    def __init__(self, max_locks: int = 1000):
        self.max_locks = max_locks
        self._locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
        self._ref_counts: dict[str, int] = {}

    def get_lock(self, key: str) -> asyncio.Lock:
        if key in self._locks:
            self._locks.move_to_end(key)
            return self._locks[key]

        while len(self._locks) >= self.max_locks:
            unref = [
                k
                for k, ref in self._ref_counts.items()
                if ref == 0 and not self._locks[k].locked()
            ]
            if not unref:
                # Evict oldest un-locked key if all referenced
                unlocked = [
                    k for k in self._locks.keys() if not self._locks[k].locked()
                ]
                if not unlocked:
                    break
                unref = [unlocked[0]]
            for k in unref:
                self._locks.pop(k, None)
                self._ref_counts.pop(k, None)
                if len(self._locks) < self.max_locks:
                    break

        lock = asyncio.Lock()
        self._locks[key] = lock
        self._ref_counts[key] = 0
        return lock

    def lock(self, key: str):
        class _LockContext:
            def __init__(ctx_self, manager: "BoundedLockManager", k: str):
                ctx_self.manager = manager
                ctx_self.key = k
                ctx_self.lk = manager.get_lock(k)

            async def __aenter__(ctx_self):
                ctx_self.manager._ref_counts[ctx_self.key] = (
                    ctx_self.manager._ref_counts.get(ctx_self.key, 0) + 1
                )
                await ctx_self.lk.acquire()
                return ctx_self.lk

            async def __aexit__(ctx_self, exc_type, exc_val, exc_tb):
                ctx_self.lk.release()
                ctx_self.manager._ref_counts[ctx_self.key] = max(
                    0, ctx_self.manager._ref_counts.get(ctx_self.key, 1) - 1
                )

        return _LockContext(self, key)

    def active_locks(self) -> int:
        return len(self._locks)
