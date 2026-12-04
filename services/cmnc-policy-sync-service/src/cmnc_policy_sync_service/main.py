import asyncio
import logging
import random
import weakref
import signal
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Final

from aio_pika import IncomingMessage
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import SecretStr

from cmnc_contracts.events import (
    PolicySyncCompletedEvent,
    PolicySyncFailedEvent,
    WanPolicyChangedEvent,
)
from cmnc_contracts.routing_keys import (
    CLASSROOM_DEVICE_WAN_POLICY_CHANGED,
    POLICY_SYNC_COMPLETED,
    POLICY_SYNC_FAILED,
)

from cmnc_policy_sync_service.classroom_client import ClassroomServiceClient
from cmnc_policy_sync_service.inventory_client import (
    InventoryClient,
    RouterConnection,
    RouterServiceStatus,
)
from cmnc_policy_sync_service.messaging import RabbitMqClient
from cmnc_policy_sync_service.mikrotik_client import MikroTikClient, PolicyApplyResult
from cmnc_policy_sync_service.schemas import DesiredBlocklistResponse
from cmnc_policy_sync_service.settings import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger(settings.service_name)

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

SERVICE_NAME: Final[str] = "policy_sync"
_shutdown_event: Final[asyncio.Event] = asyncio.Event()
_router_locks = weakref.WeakKeyDictionary()

def router_lock(router_id: int) -> asyncio.Lock:
    locks = _router_locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(router_id, asyncio.Lock())

def retry_delay(failures: int) -> float:
    base = settings.retry_base_seconds * (2 ** min(max(failures - 1, 0), 12))
    return min(max(settings.retry_base_seconds, settings.retry_max_seconds),
               base * random.uniform(1.0, 1.2))

class SyncResultDeliveryError(RuntimeError):
    """Router policy applied, but its completion could not be delivered."""
    def __init__(self, details):
        super().__init__("Policy applied; completion event delivery failed")
        self.details = details

async def publish_failure_safely(**kwargs):
    try:
        await publish_sync_failed(**kwargs)
    except Exception:
        logger.warning("Could not deliver policy failure event: router_id=%s", kwargs.get("router_id"), exc_info=True)


@dataclass(slots=True)
class SyncWorkerState:
    router: RouterConnection
    task: asyncio.Task[None]
    trigger_queue: asyncio.Queue[WanPolicyChangedEvent | None]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def request_shutdown() -> None:
    logger.info("Shutdown requested")
    _shutdown_event.set()


def configure_signal_handlers() -> None:
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, request_shutdown)


def get_runtime_inventory_client() -> InventoryClient:
    inventory_client = getattr(app.state, "inventory_client", None)

    if not isinstance(inventory_client, InventoryClient):
        raise HTTPException(status_code=503, detail="Policy sync service is not ready")

    return inventory_client


def get_runtime_classroom_client() -> ClassroomServiceClient:
    classroom_client = getattr(app.state, "classroom_client", None)

    if not isinstance(classroom_client, ClassroomServiceClient):
        raise HTTPException(status_code=503, detail="Policy sync service is not ready")

    return classroom_client


def get_runtime_rabbitmq_client() -> RabbitMqClient:
    rabbitmq = getattr(app.state, "rabbitmq", None)

    if not isinstance(rabbitmq, RabbitMqClient):
        raise HTTPException(status_code=503, detail="Policy sync service is not ready")

    return rabbitmq


@app.get("/health")
async def health() -> dict[str, str]:
    return {
        "service": settings.service_name,
        "status": "ok",
    }


@app.post("/internal/routers/{router_id}/sync-now")
async def internal_sync_router_now(router_id: int) -> dict[str, Any]:
    return await sync_router_policy_manual(
        router_id=router_id,
        inventory_client=get_runtime_inventory_client(),
        classroom_client=get_runtime_classroom_client(),
        rabbitmq=get_runtime_rabbitmq_client(),
    )


async def sync_router_policy_manual(
    *,
    router_id: int,
    inventory_client: InventoryClient,
    classroom_client: ClassroomServiceClient,
    rabbitmq: RabbitMqClient,
) -> dict[str, Any]:
    worker_id = f"{settings.service_name}:manual:{router_id}:{uuid.uuid4()}"
    started_at = now_utc()

    try:
        router = await inventory_client.get_router_connection(router_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Router not found") from exc

        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Inventory service unavailable: {exc}") from exc

    base_details: dict[str, Any] = {
        "manual": True,
        "api_host": router.api_host,
        "api_port": router.api_port,
        "api_use_ssl": router.api_use_ssl,
        "api_verify_tls": router.api_verify_tls,
    }

    if not router.is_enabled:
        return {
            "ok": False,
            "router_id": router.id,
            "router_name": router.name,
            "policy_generation": None,
            "desired_count": None,
            "added_count": None,
            "removed_count": None,
            "updated_count": None,
            "connections_killed_count": None,
            "duration_ms": 0,
            "error": "Router is disabled",
            "details": base_details,
        }

    mikrotik_client = MikroTikClient(
        base_url=router.base_url,
        username=router.api_username,
        password=SecretStr(router.api_password),
        verify_tls=router.api_verify_tls,
        timeout_seconds=settings.mikrotik_timeout_seconds,
        managed_comment_prefix=settings.managed_comment_prefix,
    )

    try:
        last_attempt_at = now_utc()
        await update_status_safely(
            inventory_client,
            router_id=router.id,
            worker_id=worker_id,
            status="starting",
            is_running=router.sync_enabled,
            heartbeat_at=last_attempt_at,
            last_started_at=started_at,
            last_attempt_at=last_attempt_at,
            consecutive_failures=0,
            details=base_details,
        )

        try:
            result_details = await sync_router_policy(
                router=router,
                classroom_client=classroom_client,
                mikrotik_client=mikrotik_client,
                rabbitmq=rabbitmq,
            )
        except Exception as exc:
            finished_at = now_utc()
            duration_ms = int((finished_at - last_attempt_at).total_seconds() * 1000)
            error_text = f"{type(exc).__name__}: {exc}"
            delivery_error = isinstance(exc, SyncResultDeliveryError)
            details: dict[str, Any] = {
                **base_details,
                **(exc.details if delivery_error else {}),
                "duration_ms": duration_ms,
            }
            if delivery_error:
                details["result_delivery_error"] = True

            logger.exception(
                "Manual policy sync request incomplete: router_id=%s, router_name=%s",
                router.id,
                router.name,
            )

            await update_status_safely(
                inventory_client,
                router_id=router.id,
                worker_id=worker_id,
                status="warning" if delivery_error else "error",
                is_running=router.sync_enabled,
                heartbeat_at=finished_at,
                last_started_at=started_at,
                last_attempt_at=last_attempt_at,
                last_error_at=finished_at,
                last_error=error_text,
                last_success_at=finished_at if delivery_error else None,
                consecutive_failures=0 if delivery_error else 1,
                details=details,
            )

            return {
                "ok": False,
                "router_id": router.id,
                "router_name": router.name,
                "policy_generation": details.get("policy_generation"),
                "desired_count": details.get("desired_count"),
                "added_count": details.get("added_count"),
                "removed_count": details.get("removed_count"),
                "updated_count": details.get("updated_count"),
                "connections_killed_count": details.get("connections_killed_count"),
                "duration_ms": duration_ms,
                "error": error_text,
                "details": details,
            }

        finished_at = now_utc()
        details = {
            **result_details,
            "manual": True,
        }

        await update_status_safely(
            inventory_client,
            router_id=router.id,
            worker_id=worker_id,
            status="ok",
            is_running=router.sync_enabled,
            heartbeat_at=finished_at,
            last_started_at=started_at,
            last_attempt_at=last_attempt_at,
            last_success_at=finished_at,
            consecutive_failures=0,
            details=details,
        )

        return {
            "ok": True,
            "router_id": router.id,
            "router_name": router.name,
            "policy_generation": details.get("policy_generation"),
            "desired_count": details.get("desired_count"),
            "added_count": details.get("added_count"),
            "removed_count": details.get("removed_count"),
            "updated_count": details.get("updated_count"),
            "connections_killed_count": details.get("connections_killed_count"),
            "duration_ms": details.get("duration_ms"),
            "error": None,
            "details": details,
        }
    finally:
        await mikrotik_client.close()


async def update_status_safely(
    inventory_client: InventoryClient,
    *,
    router_id: int,
    worker_id: str | None,
    status: RouterServiceStatus,
    is_running: bool,
    heartbeat_at: datetime | None = None,
    last_started_at: datetime | None = None,
    last_attempt_at: datetime | None = None,
    last_success_at: datetime | None = None,
    last_error_at: datetime | None = None,
    last_error: str | None = None,
    consecutive_failures: int | None = None,
    details: dict[str, object] | None = None,
) -> None:
    try:
        await inventory_client.update_router_service_status(
            router_id=router_id,
            service_name=SERVICE_NAME,
            worker_id=worker_id,
            status=status,
            is_running=is_running,
            heartbeat_at=heartbeat_at,
            last_started_at=last_started_at,
            last_attempt_at=last_attempt_at,
            last_success_at=last_success_at,
            last_error_at=last_error_at,
            last_error=last_error,
            consecutive_failures=consecutive_failures,
            details=details,
        )
    except Exception:
        logger.warning(
            "Failed to update policy sync status: router_id=%s",
            router_id,
            exc_info=True,
        )


async def publish_sync_completed(
    *,
    rabbitmq: RabbitMqClient,
    router_id: int,
    desired: DesiredBlocklistResponse,
    result: PolicyApplyResult,
) -> None:
    completed_event = PolicySyncCompletedEvent(
        router_id=router_id,
        policy_generation=desired.policy_generation,
        device_generations=desired.device_generations,
        added=result.added,
        removed=result.removed,
        connections_killed=result.connections_killed,
        errors=[],
    )

    await rabbitmq.publish_event(
        event=completed_event,
        routing_key=POLICY_SYNC_COMPLETED,
    )


async def publish_sync_failed(
    *,
    rabbitmq: RabbitMqClient,
    router_id: int,
    policy_generation: int,
    error: str,
    device_generations: dict[int, int] | None = None,
) -> None:
    failed_event = PolicySyncFailedEvent(
        router_id=router_id,
        policy_generation=policy_generation,
        device_generations=device_generations,
        error=error,
    )

    await rabbitmq.publish_event(
        event=failed_event,
        routing_key=POLICY_SYNC_FAILED,
    )


async def sync_router_policy(*, router: RouterConnection, classroom_client: ClassroomServiceClient,
                             mikrotik_client: MikroTikClient, rabbitmq: RabbitMqClient) -> dict[str, object]:
    async with router_lock(router.id):
        return await _sync_router_policy_locked(router=router, classroom_client=classroom_client,
            mikrotik_client=mikrotik_client, rabbitmq=rabbitmq)


async def _sync_router_policy_locked(
    *,
    router: RouterConnection,
    classroom_client: ClassroomServiceClient,
    mikrotik_client: MikroTikClient,
    rabbitmq: RabbitMqClient,
) -> dict[str, object]:
    started = perf_counter()

    desired_blocklist = await classroom_client.get_desired_blocklist(
        router_id=router.id,
    )

    logger.info(
        "Desired blocklist received: router_id=%s, generation=%s, "
        "address_list=%s, blocked_count=%s",
        desired_blocklist.router_id,
        desired_blocklist.policy_generation,
        desired_blocklist.address_list_name,
        len(desired_blocklist.blocked),
    )

    try:
        result = await mikrotik_client.apply_desired_blocklist(
            desired=desired_blocklist,
            kill_connections_on_block=settings.kill_connections_on_block,
        )
    except Exception as exc:
        await publish_failure_safely(rabbitmq=rabbitmq, router_id=router.id,
            policy_generation=desired_blocklist.policy_generation,
            device_generations=desired_blocklist.device_generations, error=str(exc))
        raise

    duration_ms = int((perf_counter() - started) * 1000)

    details: dict[str, object] = {
        "policy_generation": desired_blocklist.policy_generation,
        "desired_count": len(desired_blocklist.blocked),
        "added_count": result.added,
        "removed_count": result.removed,
        "updated_count": result.updated,
        "connections_killed_count": result.connections_killed,
        "duration_ms": duration_ms,
        "address_list_name": desired_blocklist.address_list_name,
        "api_host": router.api_host,
        "api_port": router.api_port,
        "api_use_ssl": router.api_use_ssl,
        "api_verify_tls": router.api_verify_tls,
    }

    if result.errors:
        error = "; ".join(result.errors)
        await publish_failure_safely(
            rabbitmq=rabbitmq,
            router_id=router.id,
            policy_generation=desired_blocklist.policy_generation,
            device_generations=desired_blocklist.device_generations,
            error=error,
        )
        raise RuntimeError(error)

    try:
        await publish_sync_completed(rabbitmq=rabbitmq, router_id=router.id,
            desired=desired_blocklist, result=result)
    except Exception as exc:
        raise SyncResultDeliveryError(details) from exc

    logger.info(
        "Policy sync completed: router_id=%s, added=%s, removed=%s, updated=%s, "
        "connections_killed=%s",
        router.id,
        result.added,
        result.removed,
        result.updated,
        result.connections_killed,
    )

    return details


async def wait_for_trigger_or_timeout(
    queue: asyncio.Queue[WanPolicyChangedEvent | None],
) -> WanPolicyChangedEvent | None:
    try:
        event = await asyncio.wait_for(
            queue.get(),
            timeout=settings.reconcile_interval_seconds,
        )
    except TimeoutError:
        return None

    if settings.trigger_debounce_seconds:
        await asyncio.sleep(settings.trigger_debounce_seconds)
    latest_event = event

    while True:
        try:
            next_event = queue.get_nowait()
        except asyncio.QueueEmpty:
            return latest_event

        if next_event is not None:
            latest_event = next_event


async def sync_router_worker(
    *,
    router: RouterConnection,
    trigger_queue: asyncio.Queue[WanPolicyChangedEvent | None],
    inventory_client: InventoryClient,
    classroom_client: ClassroomServiceClient,
    rabbitmq: RabbitMqClient,
) -> None:
    worker_id = f"{settings.service_name}:{router.id}:{uuid.uuid4()}"
    started_at = now_utc()
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error_at: datetime | None = None
    last_error: str | None = None
    consecutive_failures = 0
    first_attempt = True
    retry_not_before = 0.0
    details: dict[str, object] = {
        "api_host": router.api_host,
        "api_port": router.api_port,
        "api_use_ssl": router.api_use_ssl,
        "api_verify_tls": router.api_verify_tls,
    }

    mikrotik_client = MikroTikClient(
        base_url=router.base_url,
        username=router.api_username,
        password=SecretStr(router.api_password),
        verify_tls=router.api_verify_tls,
        timeout_seconds=settings.mikrotik_timeout_seconds,
        managed_comment_prefix=settings.managed_comment_prefix,
    )

    logger.info(
        "Policy sync worker started: router_id=%s, router_name=%s, base_url=%s",
        router.id,
        router.name,
        router.base_url,
    )

    await update_status_safely(
        inventory_client,
        router_id=router.id,
        worker_id=worker_id,
        status="starting",
        is_running=True,
        heartbeat_at=started_at,
        last_started_at=started_at,
        consecutive_failures=0,
        details=details,
    )

    try:
        while not _shutdown_event.is_set():
            heartbeat_at = now_utc()
            await update_status_safely(
                inventory_client,
                router_id=router.id,
                worker_id=worker_id,
                status="ok" if last_error is None else "warning",
                is_running=True,
                heartbeat_at=heartbeat_at,
                last_started_at=started_at,
                last_attempt_at=last_attempt_at,
                last_success_at=last_success_at,
                last_error_at=last_error_at,
                last_error=last_error,
                consecutive_failures=consecutive_failures,
                details=details,
            )

            trigger_event = None if first_attempt else await wait_for_trigger_or_timeout(trigger_queue)
            first_attempt = False
            # New events may update desired state, but cannot hammer an unavailable
            # router through an exponential retry cooldown. Keep heartbeats alive.
            while perf_counter() < retry_not_before and not _shutdown_event.is_set():
                delay = min(10.0, retry_not_before - perf_counter())
                try:
                    await asyncio.wait_for(_shutdown_event.wait(), timeout=delay)
                except TimeoutError:
                    await update_status_safely(inventory_client, router_id=router.id,
                        worker_id=worker_id, status="warning", is_running=True,
                        heartbeat_at=now_utc(), consecutive_failures=consecutive_failures,
                        last_error=last_error, details=details)
            # The snapshot will be read now, so triggers accumulated during the
            # cooldown/status I/O are already covered by this next read.
            while not trigger_queue.empty():
                next_event = trigger_queue.get_nowait()
                if next_event is not None:
                    trigger_event = next_event
            if _shutdown_event.is_set():
                break

            last_attempt_at = now_utc()
            try:
                result_details = await sync_router_policy(
                    router=router,
                    classroom_client=classroom_client,
                    mikrotik_client=mikrotik_client,
                    rabbitmq=rabbitmq,
                )

                last_success_at = now_utc()
                last_error = None
                last_error_at = None
                consecutive_failures = 0
                details = result_details
                retry_not_before = 0.0

                await update_status_safely(
                    inventory_client,
                    router_id=router.id,
                    worker_id=worker_id,
                    status="ok",
                    is_running=True,
                    heartbeat_at=last_success_at,
                    last_started_at=started_at,
                    last_attempt_at=last_attempt_at,
                    last_success_at=last_success_at,
                    consecutive_failures=0,
                    details=details,
                )
            except SyncResultDeliveryError as exc:
                # Publication failure is not a RouterOS failure. Do not publish a
                # false failed result or immediately repeat the physical operation.
                last_success_at = now_utc()
                details = {**exc.details, "result_delivery_error": True}
                consecutive_failures = 0
                last_error = str(exc)
                await update_status_safely(inventory_client, router_id=router.id,
                    worker_id=worker_id, status="warning", is_running=True,
                    heartbeat_at=last_success_at, last_success_at=last_success_at,
                    last_error=last_error, details=details)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error_at = now_utc()
                last_error = f"{type(exc).__name__}: {exc}"
                consecutive_failures += 1
                status: RouterServiceStatus = "warning" if consecutive_failures < 3 else "error"
                retry_not_before = perf_counter() + retry_delay(consecutive_failures)

                logger.exception(
                    "Policy sync failed: router_id=%s, router_name=%s, failures=%s",
                    router.id,
                    router.name,
                    consecutive_failures,
                )

                await update_status_safely(
                    inventory_client,
                    router_id=router.id,
                    worker_id=worker_id,
                    status=status,
                    is_running=True,
                    heartbeat_at=last_error_at,
                    last_started_at=started_at,
                    last_attempt_at=last_attempt_at,
                    last_success_at=last_success_at,
                    last_error_at=last_error_at,
                    last_error=last_error,
                    consecutive_failures=consecutive_failures,
                    details=details,
                )
    finally:
        await mikrotik_client.close()
        stopped_at = now_utc()
        await update_status_safely(
            inventory_client,
            router_id=router.id,
            worker_id=worker_id,
            status="disabled",
            is_running=False,
            heartbeat_at=stopped_at,
            last_started_at=started_at,
            last_attempt_at=last_attempt_at,
            last_success_at=last_success_at,
            last_error_at=last_error_at,
            last_error=last_error,
            consecutive_failures=consecutive_failures,
            details=details,
        )
        logger.info(
            "Policy sync worker stopped: router_id=%s, router_name=%s",
            router.id,
            router.name,
        )


async def cancel_worker(state: SyncWorkerState) -> None:
    state.task.cancel()
    try:
        await state.task
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Stopped policy worker had failed: router_id=%s", state.router.id)


def router_config_changed(old: RouterConnection, new: RouterConnection) -> bool:
    fields = ("api_host", "api_port", "api_use_ssl", "api_verify_tls",
              "api_username", "api_password", "is_enabled", "sync_enabled")
    return any(getattr(old, field) != getattr(new, field) for field in fields)


async def handle_wan_policy_changed(
    message: IncomingMessage,
    workers: dict[int, SyncWorkerState],
) -> None:
    async with message.process(requeue=False):
        event = WanPolicyChangedEvent.model_validate_json(message.body)

        logger.info(
            "Received WAN policy changed event: device_id=%s, classroom_id=%s, "
            "router_id=%s, generation=%s, wan_allowed=%s",
            event.device_id,
            event.classroom_id,
            event.router_id,
            event.policy_generation,
            event.wan_allowed,
        )

        state = workers.get(event.router_id)
        if state is None:
            logger.warning(
                "No active policy sync worker for event router_id=%s. "
                "The next periodic reconcile will apply it after the worker starts.",
                event.router_id,
            )
            return

        # One pending wake-up is enough: reconcile always reads current state.
        while not state.trigger_queue.empty():
            state.trigger_queue.get_nowait()
        try:
            state.trigger_queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning(
                "Policy sync trigger queue is full, compacting to one pending trigger: router_id=%s",
                event.router_id,
            )
            with suppress(asyncio.QueueEmpty):
                state.trigger_queue.get_nowait()
            state.trigger_queue.put_nowait(event)


async def supervisor(
    *,
    inventory_client: InventoryClient,
    classroom_client: ClassroomServiceClient,
    rabbitmq: RabbitMqClient,
    workers: dict[int, SyncWorkerState],
) -> None:
    try:
        while not _shutdown_event.is_set():
            try:
                routers = await inventory_client.get_active_routers()
            except Exception:
                logger.exception("Failed to load active routers from inventory service")
                routers = None

            if routers is not None:
                routers_by_id = {router.id: router for router in routers}

                for router in routers:
                    existing = workers.get(router.id)

                    if not router.sync_enabled:
                        if existing is not None:
                            logger.info(
                                "Stopping policy sync worker because sync is disabled: router_id=%s",
                                router.id,
                            )
                            await cancel_worker(existing)
                            workers.pop(router.id, None)

                        await update_status_safely(
                            inventory_client,
                            router_id=router.id,
                            worker_id=None,
                            status="disabled",
                            is_running=False,
                            heartbeat_at=now_utc(),
                            consecutive_failures=0,
                            details={
                                "reason": "sync_enabled is false",
                                "api_host": router.api_host,
                                "api_port": router.api_port,
                                "api_use_ssl": router.api_use_ssl,
                            },
                        )
                        continue

                    if existing is not None and router_config_changed(existing.router, router):
                        logger.info(
                            "Restarting policy sync worker because router settings changed: router_id=%s",
                            router.id,
                        )
                        await cancel_worker(existing)
                        workers.pop(router.id, None)
                        existing = None

                    if existing is None or existing.task.done():
                        if existing is not None and existing.task.done():
                            logger.warning(
                                "Restarting stopped policy sync worker: router_id=%s",
                                router.id,
                            )
                            await cancel_worker(existing)
                            workers.pop(router.id, None)

                        trigger_queue: asyncio.Queue[WanPolicyChangedEvent | None] = asyncio.Queue(
                            maxsize=settings.router_event_queue_max_size,
                        )
                        task = asyncio.create_task(
                            sync_router_worker(
                                router=router,
                                trigger_queue=trigger_queue,
                                inventory_client=inventory_client,
                                classroom_client=classroom_client,
                                rabbitmq=rabbitmq,
                            )
                        )
                        workers[router.id] = SyncWorkerState(
                            router=router,
                            task=task,
                            trigger_queue=trigger_queue,
                        )

                for router_id, state in list(workers.items()):
                    if router_id not in routers_by_id:
                        logger.info(
                            "Stopping policy sync worker because router is not active: router_id=%s",
                            router_id,
                        )
                        await cancel_worker(state)
                        workers.pop(router_id, None)


            try:
                await asyncio.wait_for(
                    _shutdown_event.wait(),
                    timeout=settings.supervisor_interval_seconds,
                )
            except TimeoutError:
                pass

    finally:
        for state in list(workers.values()):
            await cancel_worker(state)
        workers.clear()


async def main() -> None:
    configure_signal_handlers()

    workers: dict[int, SyncWorkerState] = {}
    inventory_client = InventoryClient(
        base_url=settings.inventory_service_url,
        timeout_seconds=settings.mikrotik_timeout_seconds,
    )
    classroom_client = ClassroomServiceClient(settings.classroom_service_url)
    rabbitmq = RabbitMqClient(settings.rabbitmq_url)

    await rabbitmq.connect()

    queue = await rabbitmq.declare_queue(
        queue_name=settings.wan_policy_changed_queue,
        routing_key=CLASSROOM_DEVICE_WAN_POLICY_CHANGED,
    )

    await queue.consume(lambda message: handle_wan_policy_changed(message, workers))

    app.state.inventory_client = inventory_client
    app.state.classroom_client = classroom_client
    app.state.rabbitmq = rabbitmq

    api_config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_level="info",
    )
    api_server = uvicorn.Server(api_config)
    api_task = asyncio.create_task(api_server.serve())
    supervisor_task = asyncio.create_task(
        supervisor(
            inventory_client=inventory_client,
            classroom_client=classroom_client,
            rabbitmq=rabbitmq,
            workers=workers,
        )
    )

    logger.info(
        "%s started: api=%s:%s",
        settings.service_name,
        settings.host,
        settings.port,
    )

    try:
        done, _pending = await asyncio.wait(
            {api_task, supervisor_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in done:
            exc = task.exception()
            if exc is not None:
                raise exc
    finally:
        _shutdown_event.set()
        api_server.should_exit = True

        for task in (supervisor_task, api_task):
            if not task.done():
                task.cancel()

        for task in (supervisor_task, api_task):
            with suppress(asyncio.CancelledError, Exception):
                await task

        await inventory_client.close()
        await classroom_client.close()
        await rabbitmq.close()


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
