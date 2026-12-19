import asyncio
from contextlib import suppress
from weakref import WeakValueDictionary

from fastapi import HTTPException


class ClassroomScreenLocks:
    def __init__(self, bridge):
        self.bridge = bridge
        self.targets = {}
        self.tasks = {}
        self.device_locks = WeakValueDictionary()

    def set(self, classroom_id, targets, active):
        targets = list(targets)
        previous = self.tasks.get(classroom_id)
        if previous:
            previous.cancel()
        if active:
            self.targets[classroom_id] = targets
        else:
            self.targets.pop(classroom_id, None)

        task = asyncio.create_task(self.run(targets, active, previous))
        self.tasks[classroom_id] = task

        def forget(completed):
            if self.tasks.get(classroom_id) is completed:
                self.tasks.pop(classroom_id, None)

        task.add_done_callback(forget)

    def _device_lock(self, device_id):
        lock = self.device_locks.get(device_id)
        if lock is None:
            lock = self.device_locks[device_id] = asyncio.Lock()
        return lock

    async def unlock_device(self, target):
        targets = self.targets.get(target.classroom_id)
        if targets is not None:
            targets[:] = [item for item in targets if item.device_id != target.device_id]

        # A check may already be setting the lock. Unlock after it finishes.
        async with self._device_lock(target.device_id):
            return await self.bridge.operate(target, "screen-on", active=False)

    async def run(self, targets, active, previous):
        if previous:
            await asyncio.gather(previous, return_exceptions=True)

        async def apply(target):
            with suppress(HTTPException, TimeoutError, ValueError):
                if active:
                    async with self._device_lock(target.device_id):
                        if target in targets:
                            await self.bridge.ensure_mode(target, "screen-off")
                else:
                    async with self.bridge.mode_capacity, asyncio.timeout(25):
                        await self.bridge.operate(target, "screen-on", active=False)

        while True:
            await asyncio.gather(*(apply(target) for target in targets))
            if not active:
                return
            await asyncio.sleep(10)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
