import asyncio
from contextlib import suppress

from fastapi import HTTPException


class ClassroomScreenLocks:
    def __init__(self, bridge):
        self.bridge = bridge
        self.targets = {}
        self.tasks = {}

    def set(self, classroom_id, targets, active):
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

    async def run(self, targets, active, previous):
        if previous:
            await asyncio.gather(previous, return_exceptions=True)

        async def apply(target):
            with suppress(HTTPException, TimeoutError, ValueError):
                if active:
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
