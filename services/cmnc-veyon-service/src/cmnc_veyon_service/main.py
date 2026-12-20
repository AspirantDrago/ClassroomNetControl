import asyncio
import hashlib
import ipaddress
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Response, Request
from pydantic import BaseModel, Field, field_validator

from cmnc_contracts.veyon_actions import DeviceAction, FEATURE_IDS
from cmnc_contracts.demo_endpoint import DemoEndpoint

from cmnc_veyon_service.command_jobs import CommandJobs, StartCommandJob, CommandResult
from cmnc_veyon_service.key_store import KeyStore
from cmnc_veyon_service.control import RemoteControl, InputEvent
from cmnc_veyon_service.user_monitor import UserMonitor
from cmnc_veyon_service.demonstrations import Demonstrations, FEATURES as DEMO_FEATURES
from cmnc_veyon_service.demo_probe import accept_probe
from cmnc_veyon_service.screen_modes import ClassroomScreenLocks
from cmnc_veyon_service.command_jobs import callback_base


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

logger = logging.getLogger("uvicorn.error.veyon")


AUTH_KEYS = "0c69b301-81b4-42d6-8fae-128cdd113314"
FEATURES = {"power-down": "6f5a27a0-0e2f-496e-afcc-7aae62eede10", "reboot": "4f7d98f0-395a-4fff-b968-e49b8d0f748c", "install-updates-and-power-down": "09bcb3a1-fc11-4d03-8cf1-efd26be8655b"}
FEATURES.update(FEATURE_IDS)
FEATURES.update(DEMO_FEATURES)
WEBAPI = os.environ.get("CMNC_VEYON_WEBAPI_URL", "http://cmnc-veyon-proxy:11080").rstrip("/")
ACTION_CONCURRENCY = int(os.environ.get("CMNC_VEYON_BULK_CONCURRENCY", "30"))
if not 1 <= ACTION_CONCURRENCY <= 128:
    raise ValueError("CMNC_VEYON_BULK_CONCURRENCY must be between 1 and 128")
TARGET_PORT = int(os.environ.get("CMNC_VEYON_TARGET_PORT", "11100"))
# Veyon waits up to 15 seconds for authentication methods on the target.
AUTHENTICATION_TIMEOUT_SECONDS = 20
FRAME_CACHE_SECONDS = 0.025
FRAMEBUFFER_ATTEMPTS = 12
FRAMEBUFFER_RETRY_DELAY = 0.35


class VeyonError(HTTPException):
    def __init__(self, status_code: int, detail: str, error_code: int | None = None):
        super().__init__(status_code, detail)
        self.error_code = error_code


class KeyInput(BaseModel):
    key_name: str = Field(default="CMNC", min_length=1, max_length=128, pattern=r"^[\w.-]+$")
    private_key: str = Field(min_length=1, max_length=65536, repr=False)


class Target(BaseModel):
    device_id: int = Field(gt=0)
    router_id: int = Field(gt=0)
    classroom_id: int = Field(gt=0)
    host: str
    width: int = Field(default=1280, ge=160, le=1920)
    quality: int = Field(default=75, ge=1, le=100)

    @field_validator("host")
    @classmethod
    def validate_host(cls, value):
        address = ipaddress.ip_address(value)
        if address.version != 4 or address.is_unspecified or address.is_multicast or address.is_loopback:
            raise ValueError("Недопустимый адрес устройства")
        return str(address)


class PowerInput(Target):
    action: Literal["power-down", "reboot", "install-updates-and-power-down"]


@dataclass
class Connection:
    uid: str
    host: str
    last_used: float
    created: float
    last_frame_warning: float = 0
    frame: tuple[bytes, str] | None = None
    frame_width: int = 0
    frame_quality: int = 0
    frame_at: float = 0


class VeyonBridge:
    def __init__(self, store: KeyStore, client: httpx.AsyncClient):
        self.store = store
        self.client = client
        self.sessions: dict[str, Connection] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.capacity = asyncio.Semaphore(8)
        self.action_capacity = asyncio.Semaphore(ACTION_CONCURRENCY)
        self.demo_hosts: set[str] = set()
        self.mode_capacity = asyncio.Semaphore(8)

    def identity(self, target: Target):
        name, pem = self.store.resolve(target.router_id, target.classroom_id)
        fingerprint = hashlib.sha256((name + pem).encode()).hexdigest()
        return f"{target.host}:{fingerprint}", name, pem

    async def checked(self, method, path, **kwargs):
        try:
            response = await self.client.request(method, WEBAPI + path, **kwargs)
        except httpx.TimeoutException as exc:
            raise HTTPException(504, "Veyon: превышено время ожидания") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Veyon недоступен: проверьте службу на устройстве и сетевое подключение") from exc
        if not response.is_success:
            message = "Ошибка подключения Veyon"
            error_code = None
            try:
                error = response.json().get("error", {})
                error_code = error.get("code")
                if error.get("code") in (4, 5, 6):
                    message = "Veyon отклонил ключ: проверьте имя, приватный ключ и соответствующий публичный ключ на устройстве"
                elif error.get("code") == 10:
                    message = "Veyon ещё не подготовил изображение экрана"
                elif isinstance(error.get("message"), str):
                    message = "Veyon: " + error["message"][:200]
            except (ValueError, AttributeError):
                pass
            raise VeyonError(504 if response.status_code in (408, 504) else 503 if response.status_code in (429, 503) else 502, message, error_code)
        return response

    async def connection(self, identity, name, pem, target):
        session = self.sessions.get(identity)
        if session and time.monotonic() - session.created < 2 * 3600:
            session.last_used = time.monotonic()
            return session
        if session:
            await self.close(identity)
        if len(self.sessions) >= 128:
            raise HTTPException(503, "Достигнут лимит подключений Veyon")
        host = target.host if TARGET_PORT == 11100 else f"{target.host}:{TARGET_PORT}"
        response = await self.checked("POST", f"/api/v1/authentication/{host}", timeout=AUTHENTICATION_TIMEOUT_SECONDS, json={"method": AUTH_KEYS, "credentials": {"keyname": name, "keydata": pem}})
        uid = response.json().get("connection-uid")
        if not isinstance(uid, str) or not uid:
            raise HTTPException(502, "Veyon вернул некорректный идентификатор подключения")
        session = Connection(uid, host, time.monotonic(), time.monotonic())
        self.sessions[identity] = session
        logger.info("Veyon authenticated device_id=%s host=%s", target.device_id, target.host)
        return session

    async def ensure_mode(self, target: Target, action: str, arguments: dict | None = None):
        async with self.mode_capacity, asyncio.timeout(25):
            identity, name, pem = self.identity(target)
            lock = self.locks.setdefault(identity, asyncio.Lock())
            async with lock:
                existing = self.sessions.get(identity)
                session = await self.connection(identity, name, pem, target)
                path = "/api/v1/feature/" + FEATURES[action]
                headers = {"Connection-Uid": session.uid}
                try:
                    if existing is session:
                        status = await self.checked("GET", path, headers=headers)
                        if status.json().get("active") is True:
                            return
                        # A reboot may leave a stale connection UID at the proxy.
                        await self.close(identity)
                        session = await self.connection(identity, name, pem, target)
                        headers = {"Connection-Uid": session.uid}
                    await self.checked("PUT", path, headers=headers, json={"active": True, "arguments": arguments or {}})
                except (HTTPException, ValueError, TimeoutError):
                    await self.close(identity)
                    raise
                finally:
                    session.last_used = time.monotonic()

    async def operate(self, target: Target, action: str | None = None, *, snapshot: bool = False, arguments: dict | None = None, active: bool = True, native_size: bool = False):
        identity, name, pem = self.identity(target)
        lock = self.locks.setdefault(identity, asyncio.Lock())
        async with (self.action_capacity if action else self.capacity), lock:
            session = await self.connection(identity, name, pem, target)
            try:
                headers = {"Connection-Uid": session.uid}
                if action:
                    await self.checked("PUT", "/api/v1/feature/" + FEATURES[action], headers=headers, json={"active": active, "arguments": arguments or {}})
                    return {"accepted": True, "device_id": target.device_id}
                # A short shared cache coalesces concurrent viewers on this
                # authenticated target without persisting screenshots to disk.
                if (not snapshot and session.frame is not None and session.frame_width == (0 if native_size else target.width)
                        and session.frame_quality == target.quality
                        and time.monotonic() - session.frame_at < FRAME_CACHE_SECONDS):
                    return session.frame
                # PNG without width/height returns the native framebuffer without
                # JPEG loss or resizing. Never reuse the monitoring JPEG cache.
                params = {"format": "png", "compression": 5} if snapshot else {
                    "format": "jpeg", "quality": target.quality, **({} if native_size else {"width": target.width})}
                # Authentication can finish before the first framebuffer arrives.
                # Keep this connection alive while waiting; never reauthenticate
                # just because the initial screen image is not ready yet.
                try:
                    async with asyncio.timeout(8):
                        for attempt in range(FRAMEBUFFER_ATTEMPTS):
                            try:
                                response = await self.checked("GET", "/api/v1/framebuffer", headers=headers, params=params)
                                break
                            except VeyonError as exc:
                                if exc.error_code != 10 or attempt == FRAMEBUFFER_ATTEMPTS - 1:
                                    raise
                                await asyncio.sleep(FRAMEBUFFER_RETRY_DELAY)
                except TimeoutError as exc:
                    raise VeyonError(503, "Veyon ещё не подготовил изображение экрана", 10) from exc
                if not response.headers.get("content-type", "").lower().startswith("image/"):
                    raise HTTPException(502, "Veyon не вернул изображение экрана")
                if snapshot:
                    if response.headers["content-type"].split(";", 1)[0].lower() != "image/png":
                        raise HTTPException(502, "Veyon не вернул снимок в формате PNG")
                    return response.content, response.headers["content-type"]
                session.frame = (response.content, response.headers["content-type"])
                session.frame_width = 0 if native_size else target.width
                session.frame_quality = target.quality
                session.frame_at = time.monotonic()
                return session.frame
            except HTTPException as exc:
                # A missing first frame is temporary, not an invalid connection.
                # Power commands are never retried automatically.
                if action is None and isinstance(exc, VeyonError) and exc.error_code == 10:
                    await self.log_missing_frame(target, session)
                else:
                    await self.close(identity)
                raise
            finally:
                session.last_used = time.monotonic()

    async def demo_frame(self, target: Target, quality: int = 100):
        # One persistent source connection; encode once in WebAPI on the server,
        # at native resolution, then share the exact JPEG bytes with all viewers.
        return await self.operate(target.model_copy(update={"quality": quality}), native_size=True)

    async def refresh_framebuffer(self, target: Target):
        identity, name, pem = self.identity(target)
        lock = self.locks.setdefault(identity, asyncio.Lock())
        async with self.capacity, lock:
            session = await self.connection(identity, name, pem, target)
            await self.checked("POST", "/api/v1/framebuffer/refresh", headers={"Connection-Uid": session.uid})
            session.frame = None
            session.frame_at = 0
            session.last_used = time.monotonic()
            return {"accepted": True, "device_id": target.device_id}

    async def read_user(self, target: Target):
        identity, name, pem = self.identity(target)
        lock = self.locks.setdefault(identity, asyncio.Lock())
        async with self.capacity, lock:
            existing = identity in self.sessions
            try:
                session = await self.connection(identity, name, pem, target)
                if not existing:
                    # User metadata is populated asynchronously after authentication.
                    await asyncio.sleep(1)
                response = await self.checked("GET", "/api/v1/user", headers={"Connection-Uid": session.uid}, timeout=5)
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("login"), str):
                    raise HTTPException(502, "Veyon вернул некорректные сведения о пользователе")
                username = data["login"].strip()
                if not username:
                    # An authenticated connection may still be initializing or
                    # reconnecting. Empty metadata then means unknown, not logout.
                    session_response = await self.checked("GET", "/api/v1/session",
                        headers={"Connection-Uid": session.uid}, timeout=5)
                    metadata = session_response.json()
                    session_id = metadata.get("sessionId") if isinstance(metadata, dict) else None
                    if type(session_id) is not int or session_id < 0:
                        raise HTTPException(503, "Veyon ещё не подготовил сведения о пользователе")
                return {"username": username[:256] or None}
            except VeyonError as exc:
                if exc.error_code in (2, 8):
                    # Proxy restart invalidates cached connection UIDs.
                    await self.close(identity)
                raise
            except ValueError as exc:
                raise HTTPException(502, "Veyon вернул некорректные сведения о пользователе") from exc
            finally:
                if not existing:
                    await self.close(identity)

    async def log_missing_frame(self, target: Target, session: Connection):
        now = time.monotonic()
        if session.last_frame_warning and now - session.last_frame_warning < 60:
            return
        session.last_frame_warning = now
        metadata = {}
        # Read only diagnostics. Never enable WebAPI debug logging: it can include
        # authentication request bodies containing private keys.
        for resource in ("session", "user"):
            try:
                response = await self.client.get(
                    WEBAPI + "/api/v1/" + resource,
                    headers={"Connection-Uid": session.uid}, timeout=2,
                )
                if response.is_success:
                    data = response.json()
                    if isinstance(data, dict):
                        if resource == "session":
                            metadata["session_id"] = data.get("sessionId")
                            metadata["session_uptime"] = data.get("sessionUptime")
                        else:
                            metadata["user_logged_in"] = bool(data.get("login"))
                else:
                    metadata[resource + "_http_status"] = response.status_code
            except (httpx.HTTPError, ValueError):
                metadata[resource + "_unavailable"] = True
        logger.warning(
            "Veyon framebuffer unavailable device_id=%s host=%s connection_age_seconds=%s diagnostics=%s",
            target.device_id, target.host, round(now - session.created), metadata,
        )

    async def close(self, identity):
        session = self.sessions.pop(identity, None)
        if session:
            with suppress(httpx.HTTPError):
                await self.client.delete(WEBAPI + f"/api/v1/authentication/{session.host}", headers={"Connection-Uid": session.uid}, timeout=2)

    async def cleanup(self):
        while True:
            await asyncio.sleep(10)
            for identity, session in list(self.sessions.items()):
                lock = self.locks.get(identity)
                if identity not in self.demo_hosts and time.monotonic() - session.last_used > 40 and lock and not lock.locked():
                    async with lock:
                        await self.close(identity)



@asynccontextmanager
async def lifespan(application):
    application.state.store = KeyStore(Path(os.environ.get("CMNC_VEYON_DATA_DIR", "/data")))
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        bridge = VeyonBridge(application.state.store, client)
        application.state.bridge = bridge
        application.state.screen_locks = ClassroomScreenLocks(bridge)
        application.state.command_jobs = CommandJobs(Path(os.environ.get("CMNC_VEYON_DATA_DIR", "/data")), bridge, Target,
            int(os.environ.get("CMNC_VEYON_COMMAND_RESULT_TIMEOUT_SECONDS", "60")), ACTION_CONCURRENCY)
        application.state.user_monitor = UserMonitor(bridge, Target, client)
        user_monitor = asyncio.create_task(application.state.user_monitor.run())
        cleaner = asyncio.create_task(bridge.cleanup())
        application.state.control = RemoteControl(bridge)
        control_cleaner = asyncio.create_task(application.state.control.cleanup())
        application.state.demo_stop_tasks = set()
        application.state.demonstrations = Demonstrations(bridge, Target,
            int(os.environ.get("CMNC_VEYON_DEMO_LISTEN_PORT", "11400")),
            fps=int(os.environ.get("CMNC_VEYON_DEMO_FPS", "10")),
            quality=int(os.environ.get("CMNC_VEYON_DEMO_QUALITY", "100")))
        await application.state.demonstrations.start()
        try:
            yield
        finally:
            await asyncio.gather(*application.state.demo_stop_tasks, return_exceptions=True)
            await application.state.demonstrations.close()
            await application.state.screen_locks.close()
            user_monitor.cancel()
            with suppress(asyncio.CancelledError):
                await user_monitor
            await application.state.command_jobs.close()
            control_cleaner.cancel()
            with suppress(asyncio.CancelledError):
                await control_cleaner
            for identity, lease in list(application.state.control.leases.items()):
                with suppress(HTTPException):
                    await application.state.control.release(identity, lease)
            cleaner.cancel()
            with suppress(asyncio.CancelledError):
                await cleaner
            for identity in list(bridge.sessions):
                await bridge.close(identity)



app = FastAPI(title="cmnc-veyon-service", lifespan=lifespan, telemetry={"logs": False})


@app.get("/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            await client.get(WEBAPI + "/api/v1/feature")
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Veyon WebAPI запускается") from exc
    return {"service": "cmnc-veyon-service", "status": "ok"}


@app.get("/internal/keys/{scope}/{scope_id}")
async def key_info(scope: Literal["router", "classroom"], scope_id: int):
    return app.state.store.metadata(scope, scope_id)


@app.put("/internal/keys/{scope}/{scope_id}")
async def save_key(scope: Literal["router", "classroom"], scope_id: int, payload: KeyInput):
    app.state.store.save(scope, scope_id, payload.key_name, payload.private_key)
    if monitor := getattr(app.state, "user_monitor", None):
        await monitor.invalidate_keys(scope, scope_id)
    return app.state.store.metadata(scope, scope_id)


@app.delete("/internal/keys/{scope}/{scope_id}")
async def delete_key(scope: Literal["router", "classroom"], scope_id: int):
    app.state.store.delete(scope, scope_id)
    if monitor := getattr(app.state, "user_monitor", None):
        await monitor.invalidate_keys(scope, scope_id)
    return {"configured": False, "key_name": "CMNC"}


@app.post("/internal/users/refresh-targets")
async def refresh_user_targets():
    await app.state.user_monitor.refresh_targets()
    return {"ok": True, "targets": len(app.state.user_monitor.targets)}


@app.post("/internal/device/frame")
async def device_frame(payload: Target):
    content, media_type = await app.state.bridge.operate(payload)
    return Response(content, media_type=media_type, headers={"Cache-Control": "no-store"})


@app.post("/internal/device/refresh")
async def refresh_device_framebuffer(payload: Target):
    return await app.state.bridge.refresh_framebuffer(payload)


@app.post("/internal/device/snapshot")
async def device_snapshot(payload: Target):
    content, media_type = await app.state.bridge.operate(payload, snapshot=True)
    return Response(content, media_type=media_type, headers={"Cache-Control": "no-store"})


class DeviceActionInput(Target, DeviceAction):
    pass


@app.post("/internal/device/action")
async def device_action(payload: DeviceActionInput):
    if payload.action == "screen-on":
        return await app.state.screen_locks.unlock_device(payload)
    if payload.action == "screen-off":
        return await app.state.screen_locks.lock_device(payload)
    return await app.state.bridge.operate(payload, payload.action,
        arguments=payload.feature_arguments())


@app.post("/internal/device/power")
async def device_power(payload: PowerInput):
    return await app.state.bridge.operate(payload, payload.action)


class ControlInput(Target):
    owner: str = Field(min_length=1, max_length=128)
    token: str | None = Field(default=None, max_length=128)
    events: list[InputEvent] = Field(default_factory=list, max_length=64)


@app.post("/internal/device/control/{action}")
async def device_control(action: Literal["start", "input", "stop"], payload: ControlInput):
    return await app.state.control.operate(payload, payload.owner, action, payload.token, payload.events)


class CommandJobReference(BaseModel):
    job_id: str = Field(min_length=1, max_length=64)
    device_id: int = Field(gt=0)
    token: str = Field(min_length=1, max_length=128, repr=False)


class CommandJobCallback(CommandJobReference, CommandResult):
    pass


@app.post("/internal/command-jobs")
async def create_command_job(payload: StartCommandJob):
    return app.state.command_jobs.create(payload)


@app.get("/internal/command-jobs/{job_id}")
async def get_command_job(job_id: str):
    return app.state.command_jobs.get(job_id)


@app.post("/internal/command-job-script")
async def get_command_script(payload: CommandJobReference):
    return {"script": app.state.command_jobs.script(payload.job_id, payload.device_id, payload.token)}


@app.post("/internal/command-job-result")
async def save_command_result(payload: CommandJobCallback):
    result = CommandResult.model_validate(payload.model_dump())
    return app.state.command_jobs.result(payload.job_id, payload.device_id, payload.token, result)


class DemoInput(DemoEndpoint):
    direct_probe_callback_url: str | None = Field(default=None, max_length=2048)

    @field_validator('direct_probe_callback_url')
    @classmethod
    def valid_probe_callback(cls, value):
        return callback_base(value) if value else None

    owner: str = Field(min_length=1, max_length=128)
    classroom_id: int = Field(gt=0)
    targets: list[Target] = Field(min_length=1, max_length=1024)
    source: Target | None = None
    mode: Literal["demo-fullscreen", "demo-window"]
    enforce: bool = False


@app.post("/internal/demonstrations")
async def start_demonstration(payload: DemoInput):
    if payload.classroom_id in app.state.screen_locks.targets:
        raise HTTPException(409, "Сначала разрешите экраны в аудитории")
    return await app.state.demonstrations.create(payload.owner, payload.classroom_id,
        [t.model_dump() for t in payload.targets], payload.source.model_dump() if payload.source else None, payload.mode,
        endpoint=DemoEndpoint(relay_host=payload.relay_host, relay_port=payload.relay_port),
        direct_probe_callback_url=payload.direct_probe_callback_url, enforce=payload.enforce)


class ClassroomScreenLockInput(BaseModel):
    active: bool
    targets: list[Target] = Field(max_length=1024)


@app.put("/internal/classrooms/{classroom_id}/screen-lock")
async def set_classroom_screen_lock(classroom_id: int, payload: ClassroomScreenLockInput):
    if payload.active and any(session.classroom_id == classroom_id
                              for session in app.state.demonstrations.sessions.values()):
        raise HTTPException(409, "Сначала остановите демонстрацию в аудитории")
    app.state.screen_locks.set(classroom_id, payload.targets, payload.active)
    return {"accepted": True}


@app.get("/internal/classrooms/{classroom_id}/screen-modes")
async def get_classroom_screen_modes(classroom_id: int):
    modes = dict.fromkeys(app.state.screen_locks.locked_device_ids(classroom_id), "screen-lock")
    for session in app.state.demonstrations.sessions.values():
        if session.enforce and session.classroom_id == classroom_id and not session.stopping:
            modes.update((target.device_id, session.mode) for target in session.targets)
    return modes


class ScreenLockOverviewRequest(BaseModel):
    classroom_ids: list[int]


@app.post("/internal/screen-locks/overview")
async def get_screen_lock_overview(payload: ScreenLockOverviewRequest):
    return sorted({
        device_id
        for classroom_id in payload.classroom_ids
        for device_id in app.state.screen_locks.locked_device_ids(classroom_id)
    })


@app.get("/internal/demonstrations/{session_id}")
async def get_demonstration(session_id: str):
    return app.state.demonstrations.get(session_id).public()


@app.post("/internal/demonstrations/{session_id}/heartbeat")
async def touch_demonstration(session_id: str):
    app.state.demonstrations.get(session_id).touched = time.monotonic()
    return {"accepted": True}


@app.delete("/internal/demonstrations/{session_id}")
async def stop_demonstration(session_id: str):
    session = app.state.demonstrations.get(session_id)
    # Stop in background so the UI is never held open by an offline recipient.
    task = asyncio.create_task(app.state.demonstrations.stop(session))
    app.state.demo_stop_tasks.add(task)
    task.add_done_callback(app.state.demo_stop_tasks.discard)
    return {"accepted": True}


@app.post("/internal/demonstrations/{session_id}/frame")
async def demonstration_frame(session_id: str, request: Request):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 2 * 1024 * 1024:
            raise HTTPException(413, "Кадр слишком большой")
    await app.state.demonstrations.upload(app.state.demonstrations.get(session_id), bytes(data))
    return {"accepted": True}


class ProbeResult(BaseModel):
    device_id: int = Field(gt=0)
    token: str = Field(min_length=20, max_length=128, repr=False)
    reachable: bool = Field(strict=True)


@app.post('/internal/demonstrations/{session_id}/probe-result')
async def native_probe_result(session_id: str, payload: ProbeResult):
    session = app.state.demonstrations.get(session_id)
    async with session.changed:
        accept_probe(session, payload.device_id, payload.token, payload.reachable)
        session.changed.notify_all()
    return {'accepted': True}
