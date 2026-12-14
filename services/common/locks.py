"""Bounded, reference-counted keyed asyncio locks.

The manager coalesces concurrent work for the same key while preventing the
process-local lock registry from growing without bound. Entries are removed as
soon as their last waiter/user exits; the capacity guard also prunes idle
entries before rejecting new keys.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass


@dataclass(slots=True)
class _LockEntry:
    lock: asyncio.Lock
    users: int = 0


class LockCapacityError(RuntimeError):
    """Raised when all keyed-lock slots are occupied by active users."""


class BoundedLockManager:
    """Manage at most ``max_locks`` keyed locks safely across asyncio tasks."""

    def __init__(self, max_locks: int = 1000) -> None:
        if isinstance(max_locks, bool) or max_locks < 1:
            raise ValueError("max_locks must be a positive integer")
        self.max_locks = int(max_locks)
        self._entries: OrderedDict[Hashable, _LockEntry] = OrderedDict()
        self._guard = asyncio.Lock()

    @property
    def size(self) -> int:
        """Current number of registered keys (primarily useful for diagnostics)."""
        return len(self._entries)

    async def _acquire_entry(self, key: Hashable) -> _LockEntry:
        async with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                # Idle entries should normally have been removed on release. This
                # defensive sweep handles cancellation/legacy state gracefully.
                for stale_key, stale_entry in tuple(self._entries.items()):
                    if stale_entry.users == 0 and not stale_entry.lock.locked():
                        self._entries.pop(stale_key, None)
                        if len(self._entries) < self.max_locks:
                            break
                if len(self._entries) >= self.max_locks:
                    raise LockCapacityError(
                        f"keyed lock capacity ({self.max_locks}) exhausted"
                    )
                entry = _LockEntry(lock=asyncio.Lock())
                self._entries[key] = entry
            entry.users += 1
            self._entries.move_to_end(key)
            return entry

    async def _release_entry(self, key: Hashable, entry: _LockEntry) -> None:
        async with self._guard:
            entry.users -= 1
            # Identity check avoids deleting a replacement entry
            if (
                entry.users <= 0
                and not entry.lock.locked()
                and self._entries.get(key) is entry
            ):
                self._entries.pop(key, None)

    async def acquire(self, key: Hashable) -> None:
        """Acquire a keyed lock (compatibility API paired with :meth:`release`)."""
        entry = await self._acquire_entry(key)
        try:
            await entry.lock.acquire()
        except BaseException:
            await self._release_entry(key, entry)
            raise

    async def release(self, key: Hashable) -> None:
        """Release a lock acquired through :meth:`acquire`."""
        async with self._guard:
            entry = self._entries.get(key)
            if entry is None or not entry.lock.locked():
                raise RuntimeError(f"lock for key {key!r} is not acquired")
            entry.lock.release()
            entry.users -= 1
            if entry.users <= 0:
                self._entries.pop(key, None)

    def active_locks(self) -> int:
        """Return the number of currently held keyed locks."""
        return sum(entry.lock.locked() for entry in self._entries.values())

    @asynccontextmanager
    async def lock(self, key: Hashable) -> AsyncIterator[None]:
        """Acquire a lock scoped to ``key`` and release its registry slot safely."""
        await self.acquire(key)
        try:
            yield
        finally:
            await self.release(key)

    async def clear(self) -> None:
        """Remove idle entries; active locks are retained until their users exit."""
        async with self._guard:
            for key, entry in tuple(self._entries.items()):
                if entry.users == 0 and not entry.lock.locked():
                    self._entries.pop(key, None)
