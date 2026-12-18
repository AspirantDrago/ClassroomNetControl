import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Literal

import httpx
import uvicorn
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response

from cmnc_maintenance_service.docker_client import DockerClient
from cmnc_maintenance_service.host_resources import get_host_resources
from cmnc_maintenance_service.schemas import (
    ContainerLogsResponse,
    ContainerRestartResponse,
    ContainersStatusResponse,
    DatabaseRestoreResponse,
    HealthResponse,
)
from cmnc_maintenance_service.settings import settings

class HealthCheckAccessFilter(logging.Filter):
    """Omit GET /health probes from Uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        _, method, path, _, _ = args
        return not (
            method == "GET"
            and isinstance(path, str)
            and path.partition("?")[0] == "/health"
        )


logging.getLogger("uvicorn.access").addFilter(HealthCheckAccessFilter())


app = FastAPI(title=settings.service_name, telemetry={"logs": False})


docker_client = DockerClient(
    socket_path=settings.docker_socket_path,
    timeout_seconds=settings.docker_request_timeout_seconds,
    container_name_prefix=settings.container_name_prefix,
)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        service=settings.service_name,
        status="ok",
    )


@app.get(
    "/internal/maintenance/containers",
    response_model=ContainersStatusResponse,
)
async def get_containers_status() -> ContainersStatusResponse:
    pending_at_start = set(pending_restarts)
    generations_at_start = restart_generations.copy()
    try:
        (containers, volumes, disk), host = await asyncio.gather(docker_client.get_containers_status(), get_host_resources())
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Docker Engine unavailable: {exc}",
        ) from exc

    pending_ids = {container_id[:12] for container_id in pending_at_start | pending_restarts}
    pending_ids.update(
        container_id for container_id, generation in restart_generations.items()
        if generations_at_start.get(container_id) != generation
    )
    for container in containers:
        container.restart_error = restart_errors.get(container.id)
        if container.id in pending_ids:
            container.state = "restarting"
            container.state_label = "запускается"
            container.health = "starting"
    return ContainersStatusResponse(containers=containers, host=host, volumes=volumes, disk=disk)


pending_restarts: set[str] = set()
restart_errors: dict[str, str] = {}
restart_generations: dict[str, int] = {}
logger = logging.getLogger(__name__)


async def perform_container_restart(container_id: str) -> None:
    try:
        # Allow the response to reach the browser before restarting a control service.
        await asyncio.sleep(1.0)
        await docker_client.restart_container(container_id)
        restart_errors.pop(container_id[:12], None)
    except Exception as exc:
        restart_errors[container_id[:12]] = f"Не удалось перезапустить контейнер: {exc}"
        logger.exception("Container restart failed: %s", container_id)
    finally:
        pending_restarts.discard(container_id)


@app.post(
    "/internal/maintenance/containers/{container_id}/restart",
    response_model=ContainerRestartResponse,
    status_code=202,
)
async def restart_container(
    container_id: str,
    background_tasks: BackgroundTasks,
) -> ContainerRestartResponse:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", container_id):
        raise HTTPException(status_code=422, detail="Invalid container id")
    try:
        canonical_id, name, _ = await docker_client.get_restart_target(container_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        status = 404 if exc.response.status_code == 404 else 502
        raise HTTPException(status_code=status, detail="Не удалось найти контейнер в Docker.") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Docker Engine unavailable: {exc}") from exc

    if canonical_id in pending_restarts:
        raise HTTPException(status_code=409, detail="Перезапуск контейнера уже запрошен.")
    pending_restarts.add(canonical_id)
    short_id = canonical_id[:12]
    restart_generations[short_id] = restart_generations.get(short_id, 0) + 1
    restart_errors.pop(canonical_id[:12], None)
    background_tasks.add_task(perform_container_restart, canonical_id)
    return ContainerRestartResponse(container_id=container_id, container_name=name, accepted=True)


@app.get(
    "/internal/maintenance/containers/{container_id}/logs",
    response_model=ContainerLogsResponse,
)
async def get_container_logs(
    container_id: str,
    tail: int | Literal["all"] = 100,
) -> ContainerLogsResponse:
    if tail not in {100, 1000, 10000, "all"}:
        raise HTTPException(status_code=422, detail="tail must be one of: 100, 1000, 10000, all")

    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", container_id):
        raise HTTPException(status_code=422, detail="Invalid container id")

    try:
        container_name, logs = await docker_client.get_container_logs(
            container_id=container_id,
            tail=tail,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Docker Engine unavailable: {exc}",
        ) from exc

    return ContainerLogsResponse(
        container_id=container_id,
        container_name=container_name,
        tail=tail,
        logs=logs,
    )


@app.get("/internal/maintenance/backups/database")
async def download_database_backup() -> Response:
    databases = settings.postgres_database_names

    try:
        backup = await docker_client.export_postgres_databases_backup(
            container_name=settings.postgres_container_name,
            databases=databases,
            user=settings.postgres_user,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Database backup failed: {exc}",
        ) from exc

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    filename = f"cmnc_databases_{timestamp}.tar"

    return Response(
        content=backup,
        media_type="application/x-tar",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.post(
    "/internal/maintenance/backups/database",
    response_model=DatabaseRestoreResponse,
)
async def upload_database_backup(
    file: UploadFile = File(...),
) -> DatabaseRestoreResponse:
    filename = file.filename or "backup.tar"
    backup = await file.read()

    if not backup:
        raise HTTPException(status_code=422, detail="Backup file is empty")

    try:
        restored_databases = await docker_client.restore_postgres_databases_backup(
            container_name=settings.postgres_container_name,
            databases=settings.postgres_database_names,
            user=settings.postgres_user,
            restore_dir=settings.postgres_restore_dir,
            backup_archive_bytes=backup,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Database restore failed: {exc}",
        ) from exc

    return DatabaseRestoreResponse(
        restored=True,
        filename=filename,
        size_bytes=len(backup),
        databases=restored_databases,
    )


def run() -> None:
    uvicorn.run(
        "cmnc_maintenance_service.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        workers=1,
    )


if __name__ == "__main__":
    run()
