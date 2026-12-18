from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    service: str
    status: str


class ContainerStatus(BaseModel):
    id: str
    name: str
    image: str
    state: str
    state_label: str
    health: str | None = None
    docker_status: str
    cpu_percent: float | None = None
    memory_usage_bytes: int | None = None
    memory_limit_bytes: int | None = None
    memory_percent: float | None = None
    disk_size_bytes: int | None = None
    disk_writable_bytes: int | None = None
    disk_read_bytes: int | None = None
    disk_write_bytes: int | None = None
    network_rx_bytes: int | None = None
    network_tx_bytes: int | None = None
    started_at: datetime | None = None
    restart_error: str | None = None


class HostResources(BaseModel):
    cpu_total_cores: int | None = None
    cpu_used_cores: float | None = None
    memory_total_bytes: int | None = None
    memory_used_bytes: int | None = None


class VolumeMount(BaseModel):
    container: str
    destination: str


class VolumeStatus(BaseModel):
    name: str
    size_bytes: int | None = None
    mounts: list[VolumeMount]


class DiskResources(BaseModel):
    total_bytes: int
    used_bytes: int
    container_bytes: int
    image_bytes: int
    cache_bytes: int
    volume_bytes: int
    partial: bool


class ContainersStatusResponse(BaseModel):
    containers: list[ContainerStatus]
    host: HostResources
    volumes: list[VolumeStatus] | None = None
    disk: DiskResources | None = None


class ContainerRestartResponse(BaseModel):
    container_id: str
    container_name: str
    accepted: bool


class ContainerLogsResponse(BaseModel):
    container_id: str
    container_name: str | None = None
    tail: int | Literal["all"]
    logs: str


class DatabaseRestoreResponse(BaseModel):
    restored: bool
    filename: str
    size_bytes: int
    databases: list[str]
