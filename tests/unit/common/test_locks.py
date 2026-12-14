"""Behavioral tests for bounded keyed single-flight locks."""

import asyncio

import pytest

from services.common.locks import BoundedLockManager, LockCapacityError


@pytest.mark.asyncio
async def test_same_key_is_serialized_and_registry_is_reclaimed():
    manager = BoundedLockManager(max_locks=4)
    active = 0
    peak = 0

    async def worker():
        nonlocal active, peak
        async with manager.lock("shared"):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    await asyncio.gather(*(worker() for _ in range(8)))
    assert peak == 1
    assert manager.size == 0


@pytest.mark.asyncio
async def test_distinct_keys_can_run_concurrently():
    manager = BoundedLockManager(max_locks=2)
    entered = asyncio.Event()

    async def worker(key):
        async with manager.lock(key):
            entered.set()
            await asyncio.sleep(0.01)

    await asyncio.gather(worker("a"), worker("b"))
    assert entered.is_set()
    assert manager.size == 0


@pytest.mark.asyncio
async def test_capacity_rejects_only_when_all_slots_are_active():
    manager = BoundedLockManager(max_locks=1)
    await manager.acquire("active")
    with pytest.raises(LockCapacityError):
        await manager.acquire("other")
    await manager.release("active")
    await manager.acquire("other")
    await manager.release("other")
    assert manager.active_locks() == 0
    assert manager.size == 0


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_leak_registry_entry():
    manager = BoundedLockManager(max_locks=1)
    await manager.acquire("key")
    waiter = asyncio.create_task(manager.acquire("key"))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await manager.release("key")
    assert manager.size == 0
