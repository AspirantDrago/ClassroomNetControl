import os
import re
from typing import Any

from cmnc_maintenance_service.schemas import DiskResources, VolumeStatus


def read_filesystem() -> tuple[int, int] | None:
    try:
        stats = os.statvfs("/docker-volumes")
    except (AttributeError, OSError):
        return None
    if not os.path.ismount("/docker-volumes"):
        return None
    return stats.f_blocks * stats.f_frsize, (stats.f_blocks - stats.f_bfree) * stats.f_frsize


def measure_images(
    images: list[Any], image_ids: set[str], prefix: str,
) -> tuple[int, bool]:
    total = 0
    counted = set()
    partial = False
    tag_prefix = re.compile(r"(?:^|[-_])" + re.escape(prefix))
    for image in images:
        if not isinstance(image, dict) or not isinstance(image_id := image.get("Id"), str) or image_id in counted:
            continue
        labels = image.get("Labels") or {}
        service = labels.get("com.docker.compose.service") if isinstance(labels, dict) else None
        tags = image.get("RepoTags") or []
        if not (
            image_id in image_ids
            or (isinstance(service, str) and service.startswith(prefix))
            or any(
                tag_prefix.search(ref.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0])
                for ref in tags if isinstance(ref, str)
            )
        ):
            continue
        counted.add(image_id)
        size = image.get("Size")
        shared = image.get("SharedSize")
        if type(size) is not int or type(shared) is not int or not 0 <= shared <= size:
            partial = True
            continue
        total += size - shared
        partial |= shared > 0
    return total, partial or not image_ids.issubset(counted)


def measure_build_cache(data: dict[str, Any], prefix: str) -> int:
    usage = data.get("BuildCacheUsage")
    items = usage.get("Items") if isinstance(usage, dict) else data.get("BuildCache")
    if not isinstance(items, list):
        return 0
    marker = re.compile(r"(?<![a-zA-Z0-9_-])" + re.escape(prefix), re.IGNORECASE)
    sizes = {}
    for item in items:
        if (
            isinstance(item, dict)
            and item.get("Shared") is False
            and isinstance(item_id := item.get("ID"), str)
            and type(size := item.get("Size")) is int
            and size >= 0
            and marker.search(str(item.get("Description") or ""))
        ):
            sizes[item_id] = size
    return sum(sizes.values())


def build_disk_resources(
    filesystem: tuple[int, int] | None,
    writable_sizes: list[int | None],
    volumes: list[VolumeStatus] | None,
    image_bytes: int,
    cache_bytes: int,
    partial: bool,
) -> DiskResources | None:
    if filesystem is None:
        return None
    total, used = filesystem
    return DiskResources(
        total_bytes=total,
        used_bytes=used,
        container_bytes=sum(size for size in writable_sizes if size is not None),
        image_bytes=image_bytes,
        cache_bytes=cache_bytes,
        volume_bytes=sum(volume.size_bytes for volume in (volumes or []) if volume.size_bytes is not None),
        partial=partial or volumes is None or any(size is None for size in writable_sizes)
        or any(volume.size_bytes is None for volume in (volumes or [])),
    )
