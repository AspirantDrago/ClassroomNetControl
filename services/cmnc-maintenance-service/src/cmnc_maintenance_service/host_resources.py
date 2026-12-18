import asyncio
from pathlib import Path

from cmnc_maintenance_service.schemas import HostResources


def read_cpu() -> tuple[int, int, int]:
    lines = Path("/proc/stat").read_text().splitlines()
    # User and nice already include guest CPU time.
    counters = [int(value) for value in lines[0].split()[1:9]]
    idle = counters[3] + counters[4]
    cores = sum(line.startswith("cpu") and line[3:4].isdigit() for line in lines)
    return sum(counters), idle, cores


async def get_host_resources() -> HostResources:
    resources = HostResources()
    try:
        memory = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in {"MemTotal", "MemAvailable"}:
                memory[key] = int(value.split()[0]) * 1024
        resources.memory_total_bytes = memory["MemTotal"]
        resources.memory_used_bytes = max(0, memory["MemTotal"] - memory["MemAvailable"])
    except (OSError, KeyError, ValueError, IndexError):
        pass

    try:
        total_before, idle_before, _ = read_cpu()
        await asyncio.sleep(1)
        total_after, idle_after, cores = read_cpu()
        resources.cpu_total_cores = cores or None
        elapsed = total_after - total_before
        idle = idle_after - idle_before
        if elapsed > 0 and cores:
            resources.cpu_used_cores = max(0, min(1, (elapsed - idle) / elapsed)) * cores
    except (OSError, ValueError, IndexError):
        pass
    return resources
