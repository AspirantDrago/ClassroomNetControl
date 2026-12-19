import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from cmnc_veyon_service import screen_modes


@pytest.mark.asyncio
async def test_classroom_lock_retries_offline_device_and_cancels_on_unlock(monkeypatch):
    attempted_twice = asyncio.Event()
    retry = asyncio.Semaphore(0)

    async def wait_for_retry(_seconds):
        await retry.acquire()

    monkeypatch.setattr(screen_modes, "asyncio", SimpleNamespace(
        create_task=asyncio.create_task, gather=asyncio.gather,
        timeout=asyncio.timeout, sleep=wait_for_retry, Lock=asyncio.Lock,
    ))

    async def apply_mode(_target, _mode):
        if ensure_mode.await_count == 1:
            raise HTTPException(503, "Offline")
        attempted_twice.set()

    ensure_mode = AsyncMock(side_effect=apply_mode)
    bridge = SimpleNamespace(ensure_mode=ensure_mode, mode_capacity=asyncio.Semaphore(1), operate=AsyncMock())
    locks = screen_modes.ClassroomScreenLocks(bridge)
    target = SimpleNamespace(device_id=1, classroom_id=7)
    try:
        locks.set(7, [target], True)
        retry.release()
        await asyncio.wait_for(attempted_twice.wait(), timeout=1)
        assert locks.targets[7] == [target]
        assert ensure_mode.await_count == 2

        locks.set(7, [target], False)
        assert 7 not in locks.targets
        await asyncio.wait_for(locks.tasks[7], timeout=1)
        bridge.operate.assert_awaited_once_with(target, "screen-on", active=False)
        assert ensure_mode.await_count == 2
    finally:
        await locks.close()


@pytest.mark.asyncio
async def test_individual_unlock_excludes_device_until_new_classroom_lock(monkeypatch):
    allow_next_check = asyncio.Semaphore(0)
    completed = asyncio.Queue()

    async def wait_for_retry(_seconds):
        await completed.put(None)
        await allow_next_check.acquire()

    monkeypatch.setattr(screen_modes, "asyncio", SimpleNamespace(
        create_task=asyncio.create_task, gather=asyncio.gather,
        timeout=asyncio.timeout, sleep=wait_for_retry, Lock=asyncio.Lock,
    ))

    bridge = SimpleNamespace(ensure_mode=AsyncMock(), operate=AsyncMock())
    locks = screen_modes.ClassroomScreenLocks(bridge)
    first = SimpleNamespace(device_id=1, classroom_id=7)
    second = SimpleNamespace(device_id=2, classroom_id=7)
    devices = [first, second]
    try:
        locks.set(7, devices, True)
        await asyncio.wait_for(completed.get(), timeout=1)
        await locks.unlock_device(first)
        bridge.operate.assert_awaited_once_with(first, "screen-on", active=False)
        assert locks.targets[7] == [second]

        bridge.ensure_mode.reset_mock()
        for _ in range(2):
            allow_next_check.release()
            await asyncio.wait_for(completed.get(), timeout=1)
        assert [call.args[0] for call in bridge.ensure_mode.await_args_list] == [second, second]

        bridge.ensure_mode.reset_mock()
        locks.set(7, devices, True)
        await asyncio.wait_for(completed.get(), timeout=1)
        assert locks.targets[7] == devices
        assert [call.args[0] for call in bridge.ensure_mode.await_args_list] == devices
    finally:
        await locks.close()


@pytest.mark.asyncio
async def test_individual_screen_lock_is_reported_until_classroom_unlock():
    bridge = SimpleNamespace(operate=AsyncMock(), mode_capacity=asyncio.Semaphore(1))
    locks = screen_modes.ClassroomScreenLocks(bridge)
    target = SimpleNamespace(device_id=1, classroom_id=7)
    try:
        await locks.lock_device(target)
        assert locks.locked_device_ids(7) == {1}
        assert not locks.locked_device_ids(8)

        locks.set(7, [target], False)
        await asyncio.wait_for(locks.tasks[7], timeout=1)
        assert not locks.locked_device_ids(7)
        bridge.operate.assert_awaited_with(target, "screen-on", active=False)
    finally:
        await locks.close()
