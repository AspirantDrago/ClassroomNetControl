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
        timeout=asyncio.timeout, sleep=wait_for_retry,
    ))

    async def apply_mode(_target, _mode):
        if ensure_mode.await_count == 1:
            raise HTTPException(503, "Offline")
        attempted_twice.set()

    ensure_mode = AsyncMock(side_effect=apply_mode)
    bridge = SimpleNamespace(ensure_mode=ensure_mode, mode_capacity=asyncio.Semaphore(1), operate=AsyncMock())
    locks = screen_modes.ClassroomScreenLocks(bridge)
    target = object()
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
