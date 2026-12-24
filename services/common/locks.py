import asyncio
import contextlib
from collections.abc import AsyncGenerator


class LockCapacityError(Exception):
    """Raised when lock manager capacity limit is reached."""


class _LockEntry:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.ref_count = 0


class BoundedLockManager:
    """In-memory lock manager with capacity bounding for cache stampede prevention."""

    def __init__(self, max_locks: int = 1000) -> None:
        self.max_locks = max_locks
        self._locks: dict[str, _LockEntry] = {}
        self._guard = asyncio.Lock()

    @property
    def size(self) -> int:
        """Total number of registered lock keys in the lock manager."""
        return len(self._locks)

    def active_locks(self) -> int:
        """Number of currently held locks."""
        return sum(1 for entry in self._locks.values() if entry.lock.locked())

    def _evict_unused_unlocked(self) -> None:
        to_remove = [k for k, v in self._locks.items() if v.ref_count <= 0 and not v.lock.locked()]
        for k in to_remove:
            self._locks.pop(k, None)

    async def acquire(self, key: str) -> None:
        """Acquire in-memory lock for the specified key with capacity bounds."""
        async with self._guard:
            entry = self._locks.get(key)
            if entry is None:
                self._evict_unused_unlocked()
                if len(self._locks) >= self.max_locks:
                    raise LockCapacityError(
                        f"Lock manager capacity limit reached ({self.max_locks} active locked keys)."
                    )
                entry = _LockEntry()
                self._locks[key] = entry
            entry.ref_count += 1

        acquired = False
        try:
            await entry.lock.acquire()
            acquired = True
        finally:
            if not acquired:
                async with self._guard:
                    entry.ref_count -= 1
                    if entry.ref_count <= 0 and not entry.lock.locked():
                        self._locks.pop(key, None)

    async def release(self, key: str) -> None:
        """Release in-memory lock for key and clean up unused registry entries."""
        async with self._guard:
            entry = self._locks.get(key)
            if entry is not None:
                if entry.lock.locked():
                    entry.lock.release()
                entry.ref_count -= 1
                if entry.ref_count <= 0 and not entry.lock.locked():
                    self._locks.pop(key, None)

    @contextlib.asynccontextmanager
    async def lock(self, key: str) -> AsyncGenerator[None, None]:
        """Async context manager wrapper for lock acquisition and release."""
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)
