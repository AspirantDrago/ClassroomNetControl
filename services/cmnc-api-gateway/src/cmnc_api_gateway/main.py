from starlette.background import BackgroundTask
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager

import asyncio
import logging
import re
import os
import ipaddress
import json
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field
import uvicorn
from fastapi import BackgroundTasks, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from cmnc_api_gateway.onvif import (
    ONVIF_ERRORS,
    authority,
    camera_quality_info,
    connection_fields,
    discover_camera_resolutions,
    prepare_camera_payload,
    public_camera,
    request_keyframe,
)
from cmnc_api_gateway.onvif_info import collect_camera_info
from cmnc_api_gateway.onvif_control import CameraAction, UnsupportedControl, camera_control
from cmnc_api_gateway.wake_on_lan import check_wol_capability, send_wol_packets
from cmnc_api_gateway.clients import ServiceClient
from cmnc_api_gateway.schemas import (
    ClassroomDashboardResponse,
    DashboardDevice,
    DeviceOverviewRow,
    DynamicDevice,
    HealthResponse,
    LoginRequest,
    PrincipalResponse,
    ResolvePrincipalResponse,
    TokenResponse,
)
from cmnc_api_gateway.settings import settings
from cmnc_contracts.camera_streams import CAMERA_QUALITY_PATTERN
from cmnc_contracts.veyon_actions import ADMIN_ACTIONS, DeviceAction
from cmnc_contracts.permissions import (
    ROLE_ADMIN,
    ROLE_MODERATOR,
    ROLE_SUPERADMIN,
    ROLE_TEACHER,
    ROLE_WORKSTATION,
    PERMISSION_CLASSROOMS_MANAGE,
    PERMISSION_CLASSROOMS_READ_ALL,
    PERMISSION_CLASSROOMS_READ_ASSIGNED,
    PERMISSION_DEVICES_MANAGE,
    PERMISSION_USERS_MANAGE_ADMIN,
    PERMISSION_USERS_MANAGE_LOWER,
    PERMISSION_WAN_CONTROL_ALL,
    PERMISSION_WAN_CONTROL_ASSIGNED,
    PERMISSION_WORKSTATIONS_MANAGE,
)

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


@asynccontextmanager
async def lifespan(app):
    clients = (auth_client, classroom_client, inventory_client, poller_client,
               policy_sync_client, maintenance_client, camera_client, ldap_client)
    async with httpx.AsyncClient(timeout=35, trust_env=False,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=30)) as veyon_http:
        app.state.veyon_http = veyon_http
        try:
            for client in clients:
                await client.start()
            yield
        finally:
            app.state.veyon_http = None
            for client in clients:
                await client.close()


app = FastAPI(title=settings.service_name, lifespan=lifespan, telemetry={"logs": False})

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

auth_client = ServiceClient(settings.auth_service_url)
classroom_client = ServiceClient(settings.classroom_service_url)
inventory_client = ServiceClient(settings.inventory_service_url)
poller_client = ServiceClient(settings.mikrotik_poller_service_url)
policy_sync_client = ServiceClient(settings.policy_sync_service_url)
maintenance_client = ServiceClient(settings.maintenance_service_url)
camera_client = ServiceClient(settings.camera_service_url)
ldap_client = ServiceClient(settings.ldap_service_url, trust_env=False)


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None

    prefix = "Bearer "

    if not authorization.startswith(prefix):
        return None

    token = authorization.removeprefix(prefix).strip()
    return token or None


def get_client_ip(request: Request) -> str | None:
    forwarded_for = request.headers.get("x-forwarded-for")

    if forwarded_for:
        return forwarded_for.split(",")[0].strip()

    if request.client is None:
        return None
    return request.client.host


async def get_current_principal(
    request: Request,
    authorization: str | None = Header(default=None),
) -> PrincipalResponse:
    bearer_token = extract_bearer_token(authorization)
    client_ip = get_client_ip(request)

    try:
        data = await auth_client.post_json(
            "/internal/auth/resolve-principal",
            json={
                "bearer_token": bearer_token,
                "client_ip": client_ip,
            },
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    response = ResolvePrincipalResponse.model_validate(data)

    if not response.authenticated or response.principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    return response.principal


def is_workstation_principal(principal: PrincipalResponse) -> bool:
    return principal.principal_type == "workstation" or principal.role == ROLE_WORKSTATION


def is_administrator(principal: PrincipalResponse) -> bool:
    return principal.principal_type == "user" and not is_workstation_principal(principal) and principal.role in {ROLE_SUPERADMIN, ROLE_ADMIN}


def has_permission(principal: PrincipalResponse, permission: str) -> bool:
    if is_workstation_principal(principal) and permission not in {
        PERMISSION_CLASSROOMS_READ_ASSIGNED, PERMISSION_WAN_CONTROL_ASSIGNED,
    }:
        return False
    return permission in principal.permissions


def require_permission(principal: PrincipalResponse, permission: str) -> None:
    if not has_permission(principal, permission):
        raise HTTPException(status_code=403, detail="Permission denied")


def require_any_permission(principal: PrincipalResponse, permissions: set[str]) -> None:
    if any(has_permission(principal, permission) for permission in permissions):
        return

    raise HTTPException(status_code=403, detail="Permission denied")


def require_user_role_management(
    principal: PrincipalResponse,
    role: str,
) -> None:
    if role == ROLE_WORKSTATION:
        raise HTTPException(
            status_code=422,
            detail="Workstation role must be managed through workstation endpoints",
        )

    if role in {ROLE_SUPERADMIN, ROLE_ADMIN}:
        if principal.principal_type != "user" or principal.role != ROLE_SUPERADMIN:
            raise HTTPException(403, "Управление администраторами доступно только суперадминистратору")
        require_permission(principal, PERMISSION_USERS_MANAGE_ADMIN)
        return

    if role in {ROLE_MODERATOR, ROLE_TEACHER}:
        require_permission(principal, PERMISSION_USERS_MANAGE_LOWER)
        return

    raise HTTPException(status_code=422, detail="Unknown role")


def filter_manageable_users(
    principal: PrincipalResponse,
    users: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if has_permission(principal, PERMISSION_USERS_MANAGE_ADMIN):
        return users

    if has_permission(principal, PERMISSION_USERS_MANAGE_LOWER):
        return [
            user
            for user in users
            if user.get("role") in {ROLE_MODERATOR, ROLE_TEACHER}
        ]

    return []


def require_workstation_management(principal: PrincipalResponse) -> None:
    require_permission(principal, PERMISSION_WORKSTATIONS_MANAGE)


def require_maintenance_access(principal: PrincipalResponse) -> None:
    if is_administrator(principal):
        return

    raise HTTPException(status_code=403, detail="Permission denied")


def ensure_workstation_payload_role(payload: dict[str, Any]) -> None:
    role = payload.get("role", ROLE_WORKSTATION)

    if role != ROLE_WORKSTATION:
        raise HTTPException(
            status_code=422,
            detail="Workstation endpoint accepts only workstation role",
        )


def can_access_all_classrooms(principal: PrincipalResponse) -> bool:
    return has_permission(principal, PERMISSION_CLASSROOMS_READ_ALL)


def can_access_service_classrooms(principal: PrincipalResponse) -> bool:
    return is_administrator(principal)


def can_view_dynamic_devices(principal: PrincipalResponse) -> bool:
    return is_administrator(principal)


def can_read_classroom_rtsp(principal: PrincipalResponse) -> bool:
    return has_permission(principal, PERMISSION_CLASSROOMS_MANAGE)


def get_camera_qualities(camera: dict[str, Any]) -> list[str]:
    return camera_quality_info(camera)["qualities"]


def get_camera_info(camera: dict[str, Any]) -> dict[str, Any]:
    info = camera_quality_info(camera)
    return {
        **info,
        "id": camera.get("id"),
        "name": camera.get("name") or "Камера",
        "enabled": bool(camera.get("is_enabled") and info["qualities"]),
        "onvif": bool(camera.get("onvif")),
    }


def get_cameras_info(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        get_camera_info(camera)
        for camera in cameras
        if isinstance(camera, dict) and camera.get("is_enabled") is True
    ]


def get_requested_camera_quality(
    payload: dict[str, Any],
    camera: dict[str, Any],
) -> str:
    raw_quality = payload.get("quality")
    qualities = get_camera_qualities(camera)

    if raw_quality is None:
        default_quality = camera.get("default_quality")

        if default_quality in qualities:
            return str(default_quality)

        if len(qualities) == 1:
            return qualities[0]

        if "sub" in qualities:
            return "sub"

        raise HTTPException(status_code=422, detail="quality is required")

    if not isinstance(raw_quality, str) or not re.fullmatch(CAMERA_QUALITY_PATTERN, raw_quality):
        raise HTTPException(status_code=422, detail="Invalid camera quality")

    if raw_quality not in qualities:
        raise HTTPException(status_code=404, detail="Camera stream is not configured")

    return str(raw_quality)


def ensure_camera_belongs_to_classroom(
    classroom_id: int,
    camera: dict[str, Any],
) -> None:
    if camera.get("classroom_id") != classroom_id:
        raise HTTPException(status_code=404, detail="Camera not found")


async def get_classroom_cameras_or_502(classroom_id: int) -> list[dict[str, Any]]:
    try:
        cameras = await classroom_client.get_json(
            f"/internal/classrooms/{classroom_id}/cameras"
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc
        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc

    if not isinstance(cameras, list):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    return [camera for camera in cameras if isinstance(camera, dict)]


async def get_camera_or_404(classroom_id: int, camera_id: int) -> dict[str, Any]:
    cameras = await get_classroom_cameras_or_502(classroom_id)

    for camera in cameras:
        if camera.get("id") == camera_id:
            ensure_camera_belongs_to_classroom(classroom_id, camera)
            return camera

    raise HTTPException(status_code=404, detail="Camera not found")



async def get_camera_source(
    classroom_id: int,
    camera_id: int,
    quality: str,
) -> dict[str, Any]:
    try:
        source = await classroom_client.get_json(
            f"/internal/classrooms/{classroom_id}/cameras/{camera_id}/source?quality={quality}"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc

    if not isinstance(source, dict) or not isinstance(source.get("rtsp_url"), str):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    return source


def serialize_classroom_for_principal(
    principal: PrincipalResponse,
    classroom: dict[str, Any],
) -> dict[str, Any]:
    data = dict(classroom)

    if not can_read_classroom_rtsp(principal):
        data.pop("rtsp_main_stream", None)
        data.pop("rtsp_sub_stream", None)

    return data


async def get_classroom_or_404(classroom_id: int) -> dict[str, Any]:
    try:
        data = await classroom_client.get_json(f"/internal/classrooms/{classroom_id}")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc

        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc

    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    return data


def ensure_service_classroom_access(
    principal: PrincipalResponse,
    classroom: dict[str, Any],
) -> None:
    if classroom.get("is_service") is not True:
        return

    if can_access_service_classrooms(principal):
        return

    raise HTTPException(status_code=404, detail="Classroom not found")


async def ensure_classroom_access(
    principal: PrincipalResponse,
    classroom_id: int,
) -> None:
    classroom = await get_classroom_or_404(classroom_id)
    ensure_service_classroom_access(principal, classroom)

    if can_access_all_classrooms(principal):
        return

    if classroom_id not in principal.classroom_ids:
        raise HTTPException(status_code=403, detail="Classroom access denied")


def require_wan_control_permission(principal: PrincipalResponse) -> None:
    if has_permission(principal, PERMISSION_WAN_CONTROL_ALL):
        return

    if has_permission(principal, PERMISSION_WAN_CONTROL_ASSIGNED):
        return

    raise HTTPException(status_code=403, detail="WAN control is not allowed")


def ip_in_subnet(
    ip: str | None,
    subnet_cidr: str,
) -> bool:
    if not ip:
        return False

    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(subnet_cidr, strict=False)
    except ValueError:
        return False


def normalize_mac_address(mac_address: str) -> str:
    return mac_address.strip().upper()


def ensure_ip_belongs_to_classroom(
    ip: str | None,
    subnet_cidr: str,
    field_name: str,
) -> None:
    if not ip:
        return

    if not ip_in_subnet(ip, subnet_cidr):
        raise HTTPException(
            status_code=409,
            detail=f"{field_name} does not belong to classroom subnet",
        )


def ensure_observed_device_has_static_lease(
    observed_device: dict[str, Any],
) -> None:
    dynamic = observed_device.get("dynamic")

    if dynamic is not False:
        raise HTTPException(
            status_code=409,
            detail=(
                "Device cannot be pinned because MikroTik DHCP lease is not static. "
                "Create a static DHCP lease on MikroTik first."
            ),
        )

    if not observed_device.get("active_ip"):
        raise HTTPException(
            status_code=409,
            detail="Device cannot be pinned because static IP was not received from MikroTik.",
        )


async def get_device_classroom_id(device_id: int) -> int | None:
    try:
        data = await classroom_client.get_json(f"/internal/devices/{device_id}")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return None
        raise

    if not isinstance(data, dict):
        return None

    classroom_id = data.get("classroom_id")

    if not isinstance(classroom_id, int):
        return None

    return classroom_id


async def ensure_wan_device_access(
    principal: PrincipalResponse,
    device_id: int,
) -> None:
    require_wan_control_permission(principal)

    classroom_id = await get_device_classroom_id(device_id)

    if classroom_id is None:
        raise HTTPException(status_code=404, detail="Device not found")

    await ensure_classroom_access(principal, classroom_id)


async def ensure_wan_classroom_access(
    principal: PrincipalResponse,
    classroom_id: int,
) -> None:
    require_wan_control_permission(principal)
    await ensure_classroom_access(principal, classroom_id)


def parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    if not isinstance(value, str):
        return None

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)

    return parsed


def get_pinned_macs(devices: list[dict[str, Any]]) -> set[str]:
    return {
        device["mac_address"].upper()
        for device in devices
        if isinstance(device.get("mac_address"), str)
    }


def find_observed_device_by_id(
    observed_devices: list[dict[str, Any]],
    observed_device_id: int,
) -> dict[str, Any] | None:
    for item in observed_devices:
        if item.get("id") == observed_device_id:
            return item

    return None


def ensure_observed_device_is_unpinned_in_classroom(
    observed_device: dict[str, Any],
    pinned_macs: set[str],
    subnet_cidr: str,
) -> None:
    mac_address = observed_device.get("mac_address")

    if not isinstance(mac_address, str):
        raise HTTPException(status_code=502, detail="Invalid inventory service response")

    if mac_address.upper() in pinned_macs:
        raise HTTPException(
            status_code=409,
            detail="Observed device is already pinned and cannot be deleted from inventory",
        )

    if not ip_in_subnet(observed_device.get("active_ip"), subnet_cidr):
        raise HTTPException(
            status_code=404,
            detail="Observed device does not belong to this classroom subnet",
        )


def get_classroom_router_id(classroom: dict[str, Any]) -> int:
    router_id = classroom.get("router_id")

    if not isinstance(router_id, int):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    return router_id


async def get_classroom_layout_and_observed_devices(
    classroom_id: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    layout = await classroom_client.get_json(
        f"/internal/classrooms/{classroom_id}/layout"
    )

    if not isinstance(layout, dict):
        raise HTTPException(status_code=502, detail="Invalid service response")

    classroom = layout.get("classroom")
    devices = layout.get("devices")

    if not isinstance(classroom, dict) or not isinstance(devices, list):
        raise HTTPException(status_code=502, detail="Invalid service response")

    router_id = get_classroom_router_id(classroom)
    observed = await inventory_client.get_json(
        f"/internal/routers/{router_id}/observed-devices"
    )

    if not isinstance(observed, dict):
        raise HTTPException(status_code=502, detail="Invalid service response")

    observed_devices = observed.get("devices")

    if not isinstance(observed_devices, list):
        raise HTTPException(status_code=502, detail="Invalid service response")

    return classroom, devices, observed_devices


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        service=settings.service_name,
        status="ok",
    )


@app.post("/api/auth/login", response_model=TokenResponse)
async def login(payload: LoginRequest) -> TokenResponse:
    try:
        data = await auth_client.post_json(
            "/internal/auth/login",
            json=payload.model_dump(),
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    return TokenResponse.model_validate(data)


@app.get("/api/me", response_model=PrincipalResponse)
async def me(
    request: Request,
    authorization: str | None = Header(default=None),
) -> PrincipalResponse:
    return await get_current_principal(request, authorization)


@app.patch("/api/me", response_model=PrincipalResponse)
async def update_me(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> PrincipalResponse:
    principal = await get_current_principal(request, authorization)

    if principal.principal_type != "user" or is_workstation_principal(principal):
        raise HTTPException(
            status_code=403,
            detail="Only user accounts can be updated",
        )

    display_name = payload.get("display_name")

    if not isinstance(display_name, str) or not display_name.strip():
        raise HTTPException(status_code=422, detail="display_name is required")

    account_payload: dict[str, Any] = {
        "display_name": display_name.strip(),
    }

    password = payload.get("password")

    if password is not None:
        if not isinstance(password, str) or not password.strip():
            raise HTTPException(
                status_code=422,
                detail="password must be a non-empty string",
            )

        account_payload["password"] = password

    try:
        data = await auth_client.patch_json(
            f"/internal/auth/users/{principal.id}/account",
            json=account_payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    return PrincipalResponse.model_validate(data)


@app.get("/api/admin/classrooms/directory")
async def admin_classroom_directory(request: Request, authorization: str | None = Header(default=None)):
    principal = await get_current_principal(request, authorization)
    require_any_permission(principal, {PERMISSION_USERS_MANAGE_ADMIN, PERMISSION_USERS_MANAGE_LOWER,
                                       PERMISSION_WORKSTATIONS_MANAGE})
    try:
        classrooms = await classroom_client.get_json("/internal/classrooms?include_inactive=true")
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc
    if not isinstance(classrooms, list):
        raise HTTPException(502, "Некорректные данные аудиторий")
    return [{"id": room["id"], "name": room["name"], "is_active": room.get("is_active", True)}
            for room in classrooms if isinstance(room, dict)
            and (room.get("is_service") is not True or can_access_service_classrooms(principal))
            and (can_access_all_classrooms(principal) or room["id"] in principal.classroom_ids)]


@app.get("/api/classrooms")
async def get_classrooms(
    request: Request,
    include_inactive: bool = False,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)

    if include_inactive and not is_administrator(principal):
        raise HTTPException(403, "Настройка доступна только администраторам")

    try:
        classrooms = await classroom_client.get_json("/internal/classrooms?include_inactive=true" if include_inactive else "/internal/classrooms")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Classroom service unavailable: {exc}") from exc

    if not isinstance(classrooms, list):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    visible_classrooms = [
        classroom
        for classroom in classrooms
        if isinstance(classroom, dict)
        and (classroom.get("is_service") is not True or can_access_service_classrooms(principal))
    ]

    if can_access_all_classrooms(principal):
        return [
            serialize_classroom_for_principal(principal, classroom)
            for classroom in visible_classrooms
        ]

    return [
        serialize_classroom_for_principal(principal, classroom)
        for classroom in visible_classrooms
        if classroom["id"] in principal.classroom_ids
    ]


def require_device_overview_access(principal: PrincipalResponse):
    if (principal.principal_type != "user" or principal.role not in {ROLE_ADMIN, ROLE_SUPERADMIN, ROLE_MODERATOR}
            or not can_access_all_classrooms(principal)):
        raise HTTPException(403, "Сводный список устройств недоступен")


class OverviewPowerRequest(BaseModel):
    action: Literal["wake", "power-down", "reboot", "wan-block", "wan-allow"] | DeviceAction
    device_ids: set[int] = Field(min_length=1)


@app.post("/api/devices/overview/power")
async def run_overview_power(
    request: Request, authorization: str | None = Header(default=None),
):
    from cmnc_api_gateway.veyon_routes import dispatch_classroom_action

    principal = await get_current_principal(request, authorization)
    require_device_overview_access(principal)
    try:
        payload = OverviewPowerRequest.model_validate(await request.json())
    except ValueError as exc:
        raise HTTPException(422, "Проверьте параметры действия и выбор ПК") from exc
    feature = payload.action if isinstance(payload.action, DeviceAction) else None
    operation = feature.action if feature is not None else payload.action
    if operation in ADMIN_ACTIONS and not is_administrator(principal):
        raise HTTPException(403, "Действие доступно только администраторам")
    if operation in {"wan-block", "wan-allow"}:
        require_wan_control_permission(principal)
    try:
        snapshot = await classroom_client.get_json("/internal/device-overview")
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Не удалось загрузить список устройств") from exc

    semaphore = asyncio.Semaphore(settings.veyon_bulk_concurrency)
    skipped = len(payload.device_ids)
    layouts = []
    for entry in snapshot["rooms"]:
        room = entry["classroom"]
        if room.get("is_service") and not can_access_service_classrooms(principal):
            continue
        protection = {"wake": "wol_protected", "wan-block": "wan_protected", "wan-allow": None}.get(
            operation, "veyon_bulk_protected")
        targets = [device for device in entry["devices"] if device["id"] in payload.device_ids
                   and not device.get("hidden_from_overview")
                   and not device.get("is_non_pc") and (protection is None or not device.get(protection))]
        if targets:
            layouts.append({"classroom": room, "devices": targets})
            skipped -= len(targets)

    async def dispatch_wan(device_id: int):
        action = "block" if operation == "wan-block" else "allow"
        try:
            async with asyncio.timeout(45), semaphore:
                await classroom_client.post_json(f"/internal/devices/{device_id}/wan/{action}")
            return {"accepted_count": 1}
        except (TimeoutError, httpx.TimeoutException):
            return {"failed_count": 1, "timeout_count": 1}
        except httpx.HTTPError:
            return {"failed_count": 1}

    async def dispatch(layout):
        if feature is not None:
            return await dispatch_classroom_action(layout, feature.action, feature, semaphore=semaphore)
        if operation in {"power-down", "reboot"}:
            return await dispatch_classroom_action(layout, operation, semaphore=semaphore)
        room, targets = layout["classroom"], layout["devices"]
        if operation in {"wan-block", "wan-allow"}:
            outcomes = await asyncio.gather(*(dispatch_wan(device["id"]) for device in targets))
            return {key: sum(result.get(key, 0) for result in outcomes)
                    for key in ("accepted_count", "failed_count", "timeout_count")}
        try:
            async with semaphore:
                router = await get_router_connection_from_inventory(get_classroom_router_id(room))
                result = await send_wol_packets(router, get_router_rest_base_url(router), room["subnet_cidr"], targets)
            return {"accepted_count": result["sent_count"], "failed_count": result["failed_count"],
                    "timeout_count": sum(bool(item.get("timed_out")) for item in result["results"])}
        except (httpx.HTTPError, HTTPException) as exc:
            timed_out = isinstance(exc, httpx.TimeoutException) or (isinstance(exc, HTTPException) and exc.status_code == 504)
            return {"accepted_count": 0, "failed_count": len(targets), "timeout_count": len(targets) if timed_out else 0}

    results = await asyncio.gather(*(dispatch(layout) for layout in layouts))
    return {**{key: sum(result.get(key, 0) for result in results)
               for key in ("accepted_count", "failed_count", "timeout_count")},
            "skipped_count": skipped, "results": []}


@app.get("/api/devices/overview", response_model=list[DeviceOverviewRow])
async def get_device_overview(request: Request, authorization: str | None = Header(default=None)):
    principal = await get_current_principal(request, authorization)
    require_device_overview_access(principal)

    try:
        snapshot = await classroom_client.get_json("/internal/device-overview")
        rooms = [
            entry for entry in snapshot["rooms"]
            if not entry["classroom"].get("is_service") or can_access_service_classrooms(principal)
        ]
        router_ids = sorted({get_classroom_router_id(entry["classroom"]) for entry in rooms})
        from cmnc_api_gateway.veyon_routes import overview_screen_locks

        locks, *observations = await asyncio.gather(
            overview_screen_locks([entry["classroom"]["id"] for entry in rooms]),
            *(inventory_client.get_json(f"/internal/routers/{router_id}/observed-devices") for router_id in router_ids),
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Не удалось загрузить сводный список устройств") from exc

    observed_by_router = {
        router_id: {device["mac_address"].upper(): device for device in result["devices"]}
        for router_id, result in zip(router_ids, observations, strict=True)
    }
    pinned_macs = {device["mac_address"].upper() for entry in snapshot["rooms"] for device in entry["devices"]}
    rows = []
    for entry in rooms:
        room = entry["classroom"]
        scope = {"classroom_id": room["id"], "classroom_name": room["name"]}
        observed = observed_by_router[get_classroom_router_id(room)]
        for device in entry["devices"]:
            if device.get("hidden_from_overview"):
                continue
            mac = device["mac_address"]
            seen = observed.get(mac.upper(), {})
            online = bool(seen.get("active"))
            user = snapshot["users"].get(str(device["id"]), {})
            known = online and not device.get("is_non_pc") and user.get("current_user_known") is True
            hostname = seen.get("hostname") or device.get("hostname")
            rows.append(DeviceOverviewRow(
                **scope, id=device["id"], kind="non-pc" if device.get("is_non_pc") else "pc",
                name=device.get("inventory_name") or hostname or mac, hostname=hostname,
                mac_address=mac, ip=device.get("static_ip") or seen.get("active_ip"),
                online=online, last_seen_at=seen.get("last_seen_at"),
                current_user_known=known, current_user=user.get("current_user") if known else None,
                powered_on=online or user.get("current_user_known") is True,
                wan_blocked=not device["wan_allowed"] if "wan_allowed" in device else None,
                screen_blocked=device["id"] in locks if locks is not None and not device.get("is_non_pc") else None,
                wan_protected=device.get("wan_protected", False),
                veyon_bulk_protected=device.get("veyon_bulk_protected", False),
                wol_protected=device.get("wol_protected", False),
            ))
        if can_view_dynamic_devices(principal):
            for mac, seen in observed.items():
                if mac in pinned_macs or not ip_in_subnet(seen.get("active_ip"), room["subnet_cidr"]):
                    continue
                rows.append(DeviceOverviewRow(
                    **scope, id=seen["id"], kind="observed", name=seen.get("hostname") or mac,
                    hostname=seen.get("hostname"),
                    mac_address=mac, ip=seen.get("active_ip"), online=bool(seen.get("active")),
                    powered_on=bool(seen.get("active")), last_seen_at=seen.get("last_seen_at"),
                ))
    return rows


@app.get(
    "/api/classrooms/{classroom_id}/dashboard",
    response_model=ClassroomDashboardResponse,
)
async def get_classroom_dashboard(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> ClassroomDashboardResponse:
    principal = await get_current_principal(request, authorization)
    await ensure_classroom_access(principal, classroom_id)

    try:
        layout = await classroom_client.get_json(
            f"/internal/classrooms/{classroom_id}/layout"
        )
        classroom = layout["classroom"]
        router_id = get_classroom_router_id(classroom)
        observed = await inventory_client.get_json(
            f"/internal/routers/{router_id}/observed-devices"
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc

        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    classroom = layout["classroom"]
    devices = layout["devices"]
    observed_devices = observed["devices"]
    layout_cameras = layout.get("cameras", [])

    if not isinstance(layout_cameras, list):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    cameras = get_cameras_info([
        item for item in layout_cameras if isinstance(item, dict)
    ])
    observed_by_mac = {
        item["mac_address"].upper(): item
        for item in observed_devices
    }

    pinned_macs = {
        device["mac_address"].upper()
        for device in devices
    }

    from cmnc_api_gateway.veyon_routes import cached_veyon_configuration, classroom_screen_modes

    modes = await classroom_screen_modes(classroom_id)
    state_times = layout.get("device_state_times", {})
    dashboard_devices: list[DashboardDevice] = []

    for device in devices:
        observed_device = observed_by_mac.get(device["mac_address"].upper())
        online = bool(observed_device and observed_device["active"])
        timing = state_times.get(str(device["id"]), {})
        user = layout.get("device_users", {}).get(str(device["id"]), {})
        user_known = online and user.get("current_user_known") is True
        wan_state = "protected" if device["wan_protected"] else (
            "allowed" if device["wan_allowed"] else "blocked"
        )

        dashboard_devices.append(
            DashboardDevice(
                **device,
                active_ip=observed_device["active_ip"] if observed_device else None,
                observed_hostname=observed_device["hostname"] if observed_device else None,
                online=online,
                screen_mode=modes.get(str(device["id"]))
                if not device.get("is_non_pc") and not device.get("veyon_bulk_protected") else None,
                current_user_known=user_known,
                current_user=user.get("current_user") if user_known else None,
                online_state_since=(
                    timing.get("online_state_since") if timing.get("online") == online else None
                ),
                wan_state_since=(
                    timing.get("wan_state_since") if timing.get("wan_state") == wan_state else None
                ),
                last_seen_at=observed_device["last_seen_at"] if observed_device else None,
            )
        )

    dynamic_devices: list[DynamicDevice] = []

    if can_view_dynamic_devices(principal):
        for item in observed_devices:
            mac = item["mac_address"].upper()

            if mac in pinned_macs:
                continue

            if not ip_in_subnet(item["active_ip"], classroom["subnet_cidr"]):
                continue

            dynamic_devices.append(DynamicDevice.model_validate(item))

    return ClassroomDashboardResponse(
        **cached_veyon_configuration(classroom),
        classroom=serialize_classroom_for_principal(principal, classroom),
        devices=dashboard_devices,
        dynamic_devices=dynamic_devices,
        cameras=cameras,
    )


@app.post("/api/admin/classrooms/{classroom_id}/observed-devices/{observed_device_id}/delete")
async def admin_delete_observed_device(
    classroom_id: int,
    observed_device_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    try:
        classroom, devices, observed_devices = await get_classroom_layout_and_observed_devices(
            classroom_id
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc
        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    observed_device = find_observed_device_by_id(
        observed_devices,
        observed_device_id,
    )

    if observed_device is None:
        raise HTTPException(status_code=404, detail="Observed device not found")

    ensure_observed_device_is_unpinned_in_classroom(
        observed_device=observed_device,
        pinned_macs=get_pinned_macs(devices),
        subnet_cidr=classroom["subnet_cidr"],
    )

    if observed_device.get("active") is not False:
        raise HTTPException(
            status_code=409,
            detail="Only inactive observed devices can be deleted manually",
        )

    try:
        return await inventory_client.post_json(
            f"/internal/routers/{get_classroom_router_id(classroom)}/observed-devices/delete",
            json={"ids": [observed_device_id]},
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/observed-devices/cleanup-stale")
async def admin_cleanup_stale_observed_devices(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    try:
        classroom, devices, observed_devices = await get_classroom_layout_and_observed_devices(
            classroom_id
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc
        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    pinned_macs = get_pinned_macs(devices)
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    ids_to_delete: list[int] = []

    for observed_device in observed_devices:
        observed_device_id = observed_device.get("id")
        if not isinstance(observed_device_id, int):
            continue

        mac_address = observed_device.get("mac_address")
        if not isinstance(mac_address, str) or mac_address.upper() in pinned_macs:
            continue

        if not ip_in_subnet(observed_device.get("active_ip"), classroom["subnet_cidr"]):
            continue

        last_seen_at = parse_datetime(observed_device.get("last_seen_at"))
        if last_seen_at is None:
            continue

        if last_seen_at < cutoff:
            ids_to_delete.append(observed_device_id)

    if not ids_to_delete:
        return {
            "deleted_ids": [],
            "deleted_count": 0,
        }

    try:
        return await inventory_client.post_json(
            f"/internal/routers/{get_classroom_router_id(classroom)}/observed-devices/delete",
            json={"ids": ids_to_delete},
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/observed-devices/cleanup-all")
async def admin_cleanup_all_observed_devices(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    try:
        classroom, devices, observed_devices = await get_classroom_layout_and_observed_devices(
            classroom_id
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc
        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    pinned_macs = get_pinned_macs(devices)
    ids_to_delete: list[int] = []

    for observed_device in observed_devices:
        observed_device_id = observed_device.get("id")
        if not isinstance(observed_device_id, int):
            continue

        mac_address = observed_device.get("mac_address")
        if not isinstance(mac_address, str) or mac_address.upper() in pinned_macs:
            continue

        if not ip_in_subnet(observed_device.get("active_ip"), classroom["subnet_cidr"]):
            continue

        ids_to_delete.append(observed_device_id)

    if not ids_to_delete:
        return {
            "deleted_ids": [],
            "deleted_count": 0,
        }

    try:
        return await inventory_client.post_json(
            f"/internal/routers/{get_classroom_router_id(classroom)}/observed-devices/delete",
            json={"ids": ids_to_delete},
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service unavailable: {exc}",
        ) from exc


@app.post("/api/classrooms/{classroom_id}/wan/block-all")
async def block_classroom_wan(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_wan_classroom_access(principal, classroom_id)

    try:
        return await classroom_client.post_json(
            f"/internal/classrooms/{classroom_id}/wan/block-all"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/classrooms/{classroom_id}/wan/allow-all")
async def allow_classroom_wan(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_wan_classroom_access(principal, classroom_id)

    try:
        return await classroom_client.post_json(
            f"/internal/classrooms/{classroom_id}/wan/allow-all"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


async def get_wol_classroom_layout(classroom_id: int) -> dict[str, Any]:
    try:
        layout = await classroom_client.get_json(f"/internal/classrooms/{classroom_id}/layout")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, "Не удалось загрузить аудиторию для WoL") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc
    if not isinstance(layout, dict) or not isinstance(layout.get("devices"), list):
        raise HTTPException(502, "Некорректные данные аудитории")
    return layout


@app.post("/api/devices/{device_id}/wake")
async def wake_device(
    device_id: int, request: Request, authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    try:
        classroom_id = await get_device_classroom_id(device_id)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc
    if classroom_id is None:
        raise HTTPException(404, "Устройство не найдено")
    await ensure_classroom_access(principal, classroom_id)
    layout = await get_wol_classroom_layout(classroom_id)
    devices = [item for item in layout["devices"] if item.get("id") == device_id]
    if not devices:
        raise HTTPException(404, "Устройство не найдено в аудитории")
    if devices[0].get("is_non_pc") and devices[0].get("wol_protected"):
        raise HTTPException(409, "Пробуждение WoL запрещено для устройства")
    classroom = layout["classroom"]
    router = await get_router_connection_from_inventory(get_classroom_router_id(classroom))
    result = await send_wol_packets(router, get_router_rest_base_url(router), classroom["subnet_cidr"], devices)
    if result["failed_count"]:
        raise HTTPException(502, result["results"][0]["error"])
    return result


@app.post("/api/classrooms/{classroom_id}/wake-all")
async def wake_classroom(
    classroom_id: int, request: Request, authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_classroom_access(principal, classroom_id)
    layout = await get_wol_classroom_layout(classroom_id)
    targets = [device for device in layout["devices"] if not device.get("wol_protected", False)]
    skipped_count = len(layout["devices"]) - len(targets)
    if not targets:
        return {"sent_count": 0, "failed_count": 0, "skipped_count": skipped_count, "results": []}
    classroom = layout["classroom"]
    router = await get_router_connection_from_inventory(get_classroom_router_id(classroom))
    result = await send_wol_packets(
        router, get_router_rest_base_url(router), classroom["subnet_cidr"], targets,
    )
    result["skipped_count"] = skipped_count
    if result["failed_count"] and not result["sent_count"]:
        raise HTTPException(502, result["results"][0]["error"])
    return result


@app.post("/api/devices/{device_id}/wan/block")
async def block_device_wan(
    device_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_wan_device_access(principal, device_id)

    try:
        return await classroom_client.post_json(
            f"/internal/devices/{device_id}/wan/block"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/devices/{device_id}/wan/allow")
async def allow_device_wan(
    device_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_wan_device_access(principal, device_id)

    try:
        return await classroom_client.post_json(
            f"/internal/devices/{device_id}/wan/allow"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc




async def proxy_inventory_admin_request(
    call,
    *,
    unavailable_detail: str = "Inventory service unavailable",
) -> Any:
    try:
        return await call()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"{unavailable_detail}: {exc}",
        ) from exc


def get_required_router_string(router: dict[str, Any], field_name: str) -> str:
    value = router.get(field_name)

    if not isinstance(value, str) or value.strip() == "":
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service response does not contain {field_name}",
        )

    return value.strip()


def get_required_router_int(router: dict[str, Any], field_name: str) -> int:
    value = router.get(field_name)

    if not isinstance(value, int):
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service response does not contain {field_name}",
        )

    return value


def get_router_bool(router: dict[str, Any], field_name: str, default: bool = False) -> bool:
    value = router.get(field_name, default)

    if isinstance(value, bool):
        return value

    return default


def get_router_rest_base_url(router: dict[str, Any]) -> str:
    scheme = "https" if router.get("api_use_ssl") is True else "http"
    host = get_required_router_string(router, "api_host")
    port = get_required_router_int(router, "api_port")
    return f"{scheme}://{host}:{port}/rest"


def get_response_preview(response: httpx.Response, limit: int = 500) -> str | None:
    try:
        text = response.text.strip()
    except UnicodeDecodeError:
        return None

    if not text:
        return None

    if len(text) <= limit:
        return text

    return f"{text[:limit]}..."


def response_looks_like_html(response: httpx.Response) -> bool:
    content_type = response.headers.get("content-type", "").lower()

    if "text/html" in content_type:
        return True

    preview = get_response_preview(response, limit=80)
    if preview is None:
        return False

    lowered = preview.lower()
    return lowered.startswith("<!doctype html") or lowered.startswith("<html")


MIKROTIK_CAPABILITY_PROBE_LIST_NAME: str = "cmnc_capability_check"
MIKROTIK_CAPABILITY_PROBE_ADDRESS: str = "198.51.100.253"
MIKROTIK_CAPABILITY_PROBE_COMMENT: str = "managed-by=cmnc; capability-check=true;"


def get_mikrotik_response_error(
    response: httpx.Response,
    *,
    expected_json_type: type | None,
) -> tuple[str | None, Any | None]:
    if response.is_redirect:
        location = response.headers.get("location") or "unknown"
        return f"Redirect response {response.status_code}; location={location}", None

    if response.status_code in {401, 403}:
        return f"Authentication or permission failed: HTTP {response.status_code}", None

    if response_looks_like_html(response):
        return "Endpoint returned HTML instead of RouterOS REST JSON", None

    if not response.is_success:
        return f"HTTP {response.status_code}", None

    if expected_json_type is None:
        return None, None

    try:
        data = response.json()
    except ValueError:
        return "Response is not valid JSON", None

    if not isinstance(data, expected_json_type):
        return f"Expected JSON {expected_json_type.__name__}, got {type(data).__name__}", data

    return None, data


async def check_mikrotik_capability_request(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    name: str,
    label: str,
    method: str,
    path: str,
    expected_json_type: type | None,
    params: dict[str, Any] | None = None,
    json_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "label": label,
        "ok": False,
        "method": method,
        "path": path,
        "status_code": None,
        "error": None,
        "redirect_location": None,
        "response_preview": None,
        "item_count": None,
    }

    try:
        response = await client.request(
            method,
            f"{base_url}{path}",
            params=params,
            json=json_payload,
        )
    except httpx.TimeoutException as exc:
        return {
            **result,
            "error": f"Timeout: {exc}",
        }
    except httpx.RequestError as exc:
        return {
            **result,
            "error": f"Request failed: {exc}",
        }

    error, data = get_mikrotik_response_error(
        response,
        expected_json_type=expected_json_type,
    )

    if error is not None:
        return {
            **result,
            "status_code": response.status_code,
            "error": error,
            "redirect_location": response.headers.get("location"),
            "response_preview": get_response_preview(response),
        }

    item_count: int | None = None
    if isinstance(data, list):
        item_count = len(data)

    return {
        **result,
        "ok": True,
        "status_code": response.status_code,
        "item_count": item_count,
    }


async def read_mikrotik_address_list_entries(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    list_name: str,
    address: str | None = None,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"list": list_name}
    if address is not None:
        params["address"] = address

    response = await client.get(
        f"{base_url}/ip/firewall/address-list",
        params=params,
    )
    error, data = get_mikrotik_response_error(response, expected_json_type=list)

    if error is not None:
        raise RuntimeError(error)

    return [item for item in data if isinstance(item, dict)]


async def delete_mikrotik_capability_probe_entries(
    client: httpx.AsyncClient,
    *,
    base_url: str,
) -> int:
    entries = await read_mikrotik_address_list_entries(
        client,
        base_url=base_url,
        list_name=MIKROTIK_CAPABILITY_PROBE_LIST_NAME,
        address=MIKROTIK_CAPABILITY_PROBE_ADDRESS,
    )

    deleted = 0
    for entry in entries:
        if entry.get("comment") != MIKROTIK_CAPABILITY_PROBE_COMMENT:
            continue

        routeros_id = entry.get(".id")
        if not routeros_id:
            continue

        response = await client.delete(
            f"{base_url}/ip/firewall/address-list/{routeros_id}"
        )
        error, _data = get_mikrotik_response_error(
            response,
            expected_json_type=None,
        )
        if error is not None:
            raise RuntimeError(error)

        deleted += 1

    return deleted


async def check_mikrotik_address_list_write_capability(
    client: httpx.AsyncClient,
    *,
    base_url: str,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": "address_list_write",
        "label": "Firewall address-list write",
        "ok": False,
        "method": "PUT/DELETE",
        "path": "/ip/firewall/address-list",
        "status_code": None,
        "error": None,
        "redirect_location": None,
        "response_preview": None,
        "item_count": None,
    }

    try:
        await delete_mikrotik_capability_probe_entries(client, base_url=base_url)

        response = await client.put(
            f"{base_url}/ip/firewall/address-list",
            json={
                "list": MIKROTIK_CAPABILITY_PROBE_LIST_NAME,
                "address": MIKROTIK_CAPABILITY_PROBE_ADDRESS,
                "comment": MIKROTIK_CAPABILITY_PROBE_COMMENT,
                "disabled": "true",
            },
        )
        error, _data = get_mikrotik_response_error(
            response,
            expected_json_type=None,
        )
        if error is not None:
            return {
                **result,
                "status_code": response.status_code,
                "error": error,
                "redirect_location": response.headers.get("location"),
                "response_preview": get_response_preview(response),
            }

        entries = await read_mikrotik_address_list_entries(
            client,
            base_url=base_url,
            list_name=MIKROTIK_CAPABILITY_PROBE_LIST_NAME,
            address=MIKROTIK_CAPABILITY_PROBE_ADDRESS,
        )
        exists = any(
            entry.get("comment") == MIKROTIK_CAPABILITY_PROBE_COMMENT
            for entry in entries
        )

        if not exists:
            return {
                **result,
                "status_code": response.status_code,
                "error": "Probe address-list entry was not created",
            }

        return {
            **result,
            "ok": True,
            "status_code": response.status_code,
            "item_count": 1,
        }
    except httpx.TimeoutException as exc:
        return {
            **result,
            "error": f"Timeout: {exc}",
        }
    except httpx.RequestError as exc:
        return {
            **result,
            "error": f"Request failed: {exc}",
        }
    except Exception as exc:
        return {
            **result,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        try:
            await delete_mikrotik_capability_probe_entries(client, base_url=base_url)
        except Exception:
            pass


async def check_mikrotik_router_capabilities(router: dict[str, Any]) -> dict[str, Any]:
    router_id = router.get("id")
    base_url = get_router_rest_base_url(router)
    username = get_required_router_string(router, "api_username")
    password = get_required_router_string(router, "api_password")
    verify_tls = get_router_bool(router, "api_verify_tls")

    async with httpx.AsyncClient(
        timeout=10.0,
        verify=verify_tls,
        auth=(username, password),
        follow_redirects=False,
    ) as client:
        capabilities = [
            await check_mikrotik_capability_request(
                client, base_url=base_url, name="ip_addresses_read",
                label="IP addresses and interfaces read", method="GET",
                path="/ip/address", expected_json_type=list,
            ),
            await check_wol_capability(client, base_url),
            await check_mikrotik_capability_request(
                client,
                base_url=base_url,
                name="system_resource",
                label="System resource read",
                method="GET",
                path="/system/resource",
                expected_json_type=dict,
            ),
            await check_mikrotik_capability_request(
                client,
                base_url=base_url,
                name="system_identity",
                label="System identity read",
                method="GET",
                path="/system/identity",
                expected_json_type=dict,
            ),
            await check_mikrotik_capability_request(
                client,
                base_url=base_url,
                name="dhcp_leases_read",
                label="DHCP leases read",
                method="GET",
                path="/ip/dhcp-server/lease",
                expected_json_type=list,
            ),
            await check_mikrotik_capability_request(
                client,
                base_url=base_url,
                name="address_list_read",
                label="Firewall address-list read",
                method="GET",
                path="/ip/firewall/address-list",
                params={"list": MIKROTIK_CAPABILITY_PROBE_LIST_NAME},
                expected_json_type=list,
            ),
            await check_mikrotik_address_list_write_capability(
                client,
                base_url=base_url,
            ),
            await check_mikrotik_capability_request(
                client,
                base_url=base_url,
                name="connections_read",
                label="Firewall connections read",
                method="POST",
                path="/ip/firewall/connection/print",
                json_payload={
                    ".proplist": [".id", "src-address"],
                    ".query": ["src-address=127.0.0.1"],
                },
                expected_json_type=list,
            ),
        ]

    return {
        "ok": all(bool(item.get("ok")) for item in capabilities),
        "router_id": router_id if isinstance(router_id, int) else None,
        "base_url": base_url,
        "verify_tls": verify_tls,
        "capabilities": capabilities,
    }


async def get_router_connection_from_inventory(router_id: int) -> dict[str, Any]:
    try:
        router = await inventory_client.get_json(
            f"/internal/routers/{router_id}/connection"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Inventory service unavailable: {exc}",
        ) from exc

    if not isinstance(router, dict):
        raise HTTPException(status_code=502, detail="Invalid inventory service response")

    return router


async def test_mikrotik_router_connection(router: dict[str, Any]) -> dict[str, Any]:
    router_id = router.get("id")
    base_url = get_router_rest_base_url(router)
    checked_url = f"{base_url}/system/resource"
    username = get_required_router_string(router, "api_username")
    password = get_required_router_string(router, "api_password")
    verify_tls = get_router_bool(router, "api_verify_tls")

    base_result: dict[str, Any] = {
        "ok": False,
        "router_id": router_id if isinstance(router_id, int) else None,
        "base_url": base_url,
        "checked_url": checked_url,
        "verify_tls": verify_tls,
        "status_code": None,
        "error": None,
        "redirect_location": None,
        "response_preview": None,
        "resource": None,
        "identity": None,
    }

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            verify=verify_tls,
            auth=(username, password),
            follow_redirects=False,
        ) as client:
            response = await client.get(checked_url)

            identity_response: httpx.Response | None = None
            if response.is_success:
                try:
                    identity_response = await client.get(f"{base_url}/system/identity")
                except httpx.HTTPError:
                    identity_response = None
    except httpx.TimeoutException as exc:
        return {
            **base_result,
            "error": f"MikroTik REST API timeout: {exc}",
        }
    except httpx.ConnectError as exc:
        return {
            **base_result,
            "error": f"Cannot connect to MikroTik REST API: {exc}",
        }
    except httpx.RequestError as exc:
        return {
            **base_result,
            "error": f"MikroTik REST API request failed: {exc}",
        }

    preview = get_response_preview(response)
    redirect_location = response.headers.get("location")

    if response.is_redirect:
        return {
            **base_result,
            "status_code": response.status_code,
            "redirect_location": redirect_location,
            "response_preview": preview,
            "error": (
                "MikroTik REST API returned redirect. "
                "Usually this means that the configured host/port points to a web UI "
                "or to a non-REST endpoint instead of RouterOS REST API."
            ),
        }

    if response.status_code in {401, 403}:
        return {
            **base_result,
            "status_code": response.status_code,
            "response_preview": preview,
            "error": "MikroTik REST API authentication failed. Check username and password.",
        }

    if response_looks_like_html(response):
        return {
            **base_result,
            "status_code": response.status_code,
            "response_preview": preview,
            "error": (
                "The endpoint returned HTML, not RouterOS REST JSON. "
                "Check that REST API is enabled and host/port are correct."
            ),
        }

    if not response.is_success:
        return {
            **base_result,
            "status_code": response.status_code,
            "response_preview": preview,
            "error": f"MikroTik REST API returned HTTP {response.status_code}.",
        }

    try:
        resource = response.json()
    except ValueError:
        return {
            **base_result,
            "status_code": response.status_code,
            "response_preview": preview,
            "error": "MikroTik REST API returned non-JSON response.",
        }

    if not isinstance(resource, dict):
        return {
            **base_result,
            "status_code": response.status_code,
            "response_preview": preview,
            "error": "MikroTik REST API resource response is not an object.",
        }

    identity: dict[str, Any] | None = None
    if identity_response is not None and identity_response.is_success:
        try:
            identity_raw = identity_response.json()
            if isinstance(identity_raw, dict):
                identity = identity_raw
        except ValueError:
            identity = None

    return {
        **base_result,
        "ok": True,
        "status_code": response.status_code,
        "resource": resource,
        "identity": identity,
    }


@app.get("/api/admin/routers")
async def admin_get_routers(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    return await proxy_inventory_admin_request(
        lambda: inventory_client.get_json("/internal/routers")
    )


@app.post("/api/admin/routers")
async def admin_create_router(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    return await proxy_inventory_admin_request(
        lambda: inventory_client.post_json(
            "/internal/routers",
            json=payload,
        )
    )


@app.patch("/api/admin/routers/{router_id}")
async def admin_update_router(
    router_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    return await proxy_inventory_admin_request(
        lambda: inventory_client.patch_json(
            f"/internal/routers/{router_id}",
            json=payload,
        )
    )


@app.post("/api/admin/routers/{router_id}/test-connection")
async def admin_test_router_connection(
    router_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    router = await get_router_connection_from_inventory(router_id)

    return await test_mikrotik_router_connection(router)


@app.post("/api/admin/routers/{router_id}/check-capabilities")
async def admin_check_router_capabilities(
    router_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    router = await get_router_connection_from_inventory(router_id)

    return await check_mikrotik_router_capabilities(router)


@app.post("/api/admin/routers/{router_id}/poll-now")
async def admin_poll_router_now(
    router_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        return await poller_client.post_json(
            f"/internal/routers/{router_id}/poll-now"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Poller service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/routers/{router_id}/sync-now")
async def admin_sync_router_now(
    router_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        return await policy_sync_client.post_json(
            f"/internal/routers/{router_id}/sync-now"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Policy sync service unavailable: {exc}",
        ) from exc


@app.get("/api/admin/routers/status")
async def admin_get_routers_status(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    return await proxy_inventory_admin_request(
        lambda: inventory_client.get_json("/internal/routers/status")
    )


@app.get("/api/admin/routers/{router_id}/status")
async def admin_get_router_status(
    router_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    return await proxy_inventory_admin_request(
        lambda: inventory_client.get_json(f"/internal/routers/{router_id}/status")
    )


@app.post("/api/admin/classrooms")
async def admin_create_classroom(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        return await classroom_client.post_json(
            "/internal/classrooms",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/admin/classrooms/reorder")
async def admin_reorder_classrooms(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    if not is_administrator(principal):
        raise HTTPException(403, "Действие доступно только администраторам")
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    try:
        return await classroom_client.post_json("/internal/classrooms/reorder", json=payload)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.json().get("detail", "Ошибка сохранения порядка")) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc


@app.patch("/api/admin/classrooms/{classroom_id}")
async def admin_update_classroom(
    classroom_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        client = auth_client if payload.get("is_active") is True else classroom_client
        path = f"/internal/admin/classrooms/{classroom_id}/activate" if payload.get("is_active") is True else f"/internal/classrooms/{classroom_id}"
        return await client.patch_json(
            path,
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.json().get("detail", "Ошибка изменения аудитории"),
        ) from exc




class ClassroomDeleteConfirmation(BaseModel):
    confirmed: Literal[True]


@app.delete("/api/admin/classrooms/{classroom_id}")
async def admin_delete_classroom(
    classroom_id: int,
    payload: ClassroomDeleteConfirmation,
    request: Request,
    authorization: str | None = Header(default=None),
):
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    try:
        return await auth_client.delete_json(f"/internal/admin/classrooms/{classroom_id}")
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", "Не удалось удалить аудиторию")
        except (ValueError, AttributeError):
            detail = "Не удалось удалить аудиторию"
        raise HTTPException(exc.response.status_code, detail) from exc
    except httpx.RequestError as exc:
        raise HTTPException(503, "Не удалось подтвердить удаление. Повторите запрос.") from exc


@app.get("/api/admin/classrooms/{classroom_id}/cameras")
async def admin_get_classroom_cameras(
    classroom_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        cameras = await classroom_client.get_json(
            f"/internal/classrooms/{classroom_id}/cameras"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc

    if not isinstance(cameras, list):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    return [public_camera(camera) for camera in cameras]


@app.post("/api/admin/classrooms/{classroom_id}/cameras")
async def admin_create_classroom_camera(
    classroom_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    payload = await prepare_camera_payload(payload)

    try:
        return public_camera(await classroom_client.post_json(
            f"/internal/classrooms/{classroom_id}/cameras",
            json=payload,
        ))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/cameras/reorder")
async def admin_reorder_classroom_cameras(
    classroom_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> list[dict[str, Any]]:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    await ensure_classroom_access(principal, classroom_id)

    try:
        cameras = await classroom_client.post_json(
            f"/internal/classrooms/{classroom_id}/cameras/reorder", json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, detail=f"Classroom service unavailable: {exc}") from exc

    if not isinstance(cameras, list):
        raise HTTPException(502, detail="Invalid classroom service response")
    return [public_camera(camera) for camera in cameras]


@app.patch("/api/admin/classrooms/{classroom_id}/cameras/{camera_id}")
async def admin_update_classroom_camera(
    classroom_id: int,
    camera_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    if payload.get("onvif") is not None:
        existing = await get_camera_or_404(classroom_id, camera_id)
        payload = await prepare_camera_payload(payload, existing)

    try:
        return public_camera(await classroom_client.patch_json(
            f"/internal/classrooms/{classroom_id}/cameras/{camera_id}",
            json=payload,
        ))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/cameras/test")
async def admin_test_classroom_camera(
    classroom_id: int,
    payload: dict[str, Any],
    request: Request,
    camera_id: int | None = None,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)
    await ensure_classroom_access(principal, classroom_id)
    existing = await get_camera_or_404(classroom_id, camera_id) if camera_id is not None else None
    prepared = await prepare_camera_payload(payload, existing, force_refresh=True)
    info = camera_quality_info(prepared)
    if prepared.get("onvif"):
        return info
    if not info["qualities"]:
        raise HTTPException(status_code=422, detail="Укажите хотя бы один RTSP-поток.")

    quality = info["default_quality"]
    rtsp_url = prepared.get(f"rtsp_{quality}_stream")
    if not isinstance(rtsp_url, str) or not rtsp_url.startswith(("rtsp://", "rtsps://")):
        raise HTTPException(status_code=422, detail="Укажите корректный адрес RTSP.")
    try:
        await camera_client.post_json(
            "/internal/camera/test", json={"rtsp_url": rtsp_url, "quality": quality}, timeout_seconds=40,
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=422, detail="Не удалось запустить RTSP-поток выбранного качества.") from None
    return info


@app.delete("/api/admin/classrooms/{classroom_id}/cameras/{camera_id}", status_code=204)
async def admin_delete_classroom_camera(
    classroom_id: int,
    camera_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Response:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_CLASSROOMS_MANAGE)

    try:
        async with httpx.AsyncClient() as client:
            response = await client.delete(
                f"{settings.classroom_service_url}/internal/classrooms/{classroom_id}/cameras/{camera_id}"
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Classroom service unavailable: {exc}",
        ) from exc

    return Response(status_code=204)


@app.post("/api/admin/devices")
async def admin_create_device(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    if payload.get("is_pinned") is True:
        raise HTTPException(
            status_code=409,
            detail=(
                "Pinned devices must be created through "
                "/api/admin/classrooms/{classroom_id}/devices/pin-observed "
                "so MikroTik static DHCP lease can be verified."
            ),
        )

    try:
        return await classroom_client.post_json(
            "/internal/devices",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


async def refresh_veyon_user_schedule():
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            response = await client.post(settings.veyon_service_url.rstrip("/") + "/internal/users/refresh-targets")
            response.raise_for_status()
    except httpx.HTTPError:
        logging.getLogger(__name__).warning("Veyon schedule notification failed; periodic refresh will retry")


@app.patch("/api/admin/devices/{device_id}")
async def admin_update_device(
    device_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    allowed_payload = {
        key: value
        for key, value in payload.items()
        if key in {
            "inventory_name", "row_index", "column_index", "wan_protected",
            "veyon_bulk_protected", "wol_protected", "is_non_pc", "hidden_from_overview",
        }
    }

    try:
        result = await classroom_client.patch_json(
            f"/internal/devices/{device_id}",
            json=allowed_payload,
        )
        if "is_non_pc" in allowed_payload:
            return JSONResponse(result, background=BackgroundTask(refresh_veyon_user_schedule))
        return result
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/devices/{device_id}/grid-edge")
async def admin_place_device_at_grid_edge(
    classroom_id: int,
    device_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    if not is_administrator(principal):
        raise HTTPException(403, "Действие доступно только администраторам")
    require_permission(principal, PERMISSION_DEVICES_MANAGE)
    await ensure_classroom_access(principal, classroom_id)
    try:
        return await classroom_client.post_json(
            f"/internal/classrooms/{classroom_id}/devices/{device_id}/grid-edge", json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc


@app.post("/api/admin/devices/{device_id}/pin")
async def admin_pin_device(
    device_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    try:
        return await classroom_client.post_json(
            f"/internal/devices/{device_id}/pin",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/admin/devices/{device_id}/unpin")
async def admin_unpin_device(
    device_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    try:
        return await classroom_client.post_json(
            f"/internal/devices/{device_id}/unpin",
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


@app.post("/api/admin/classrooms/{classroom_id}/devices/pin-observed")
async def admin_pin_observed_device(
    classroom_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_permission(principal, PERMISSION_DEVICES_MANAGE)

    raw_mac_address = payload.get("mac_address")
    if not isinstance(raw_mac_address, str) or not raw_mac_address.strip():
        raise HTTPException(status_code=422, detail="mac_address is required")

    row_index = payload.get("row_index")
    if row_index is not None and not isinstance(row_index, int):
        raise HTTPException(status_code=422,
                            detail="row_index must be an integer or null")

    column_index = payload.get("column_index")
    if column_index is not None and not isinstance(column_index, int):
        raise HTTPException(status_code=422,
                            detail="column_index must be an integer or null")

    wan_protected = payload.get("wan_protected", True)
    if not isinstance(wan_protected, bool):
        raise HTTPException(status_code=422, detail="wan_protected must be a boolean")

    is_non_pc = payload.get("is_non_pc", False)
    if not isinstance(is_non_pc, bool):
        raise HTTPException(422, "is_non_pc must be a boolean")
    veyon_bulk_protected = payload.get("veyon_bulk_protected", False)
    if not isinstance(veyon_bulk_protected, bool):
        raise HTTPException(status_code=422, detail="veyon_bulk_protected must be a boolean")

    wol_protected = payload.get("wol_protected", False)
    if not isinstance(wol_protected, bool):
        raise HTTPException(status_code=422, detail="wol_protected must be a boolean")

    hidden_from_overview = payload.get("hidden_from_overview", False)
    if not isinstance(hidden_from_overview, bool):
        raise HTTPException(422, "hidden_from_overview must be a boolean")

    raw_inventory_name = payload.get("inventory_name")
    if raw_inventory_name is not None and not isinstance(raw_inventory_name, str):
        raise HTTPException(status_code=422, detail="inventory_name must be a string")

    inventory_name_from_request = (
        raw_inventory_name.strip()
        if isinstance(raw_inventory_name, str) and raw_inventory_name.strip()
        else None
    )

    mac_address = normalize_mac_address(raw_mac_address)

    try:
        layout = await classroom_client.get_json(
            f"/internal/classrooms/{classroom_id}/layout"
        )
        classroom = layout["classroom"]
        router_id = get_classroom_router_id(classroom)
        observed = await inventory_client.get_json(
            f"/internal/routers/{router_id}/observed-devices"
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise HTTPException(status_code=404, detail="Classroom not found") from exc

        raise HTTPException(status_code=502, detail=exc.response.text) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    classroom = layout["classroom"]
    observed_devices = observed["devices"]

    observed_device = None

    for item in observed_devices:
        if normalize_mac_address(item["mac_address"]) == mac_address:
            observed_device = item
            break

    if observed_device is None:
        raise HTTPException(
            status_code=404,
            detail="Observed device with this MAC was not found in inventory",
        )

    ensure_observed_device_has_static_lease(observed_device)

    static_ip = observed_device["active_ip"]

    ensure_ip_belongs_to_classroom(
        ip=static_ip,
        subnet_cidr=classroom["subnet_cidr"],
        field_name="static_ip",
    )

    inventory_name = (
        inventory_name_from_request
        or observed_device.get("hostname")
        or f"Device {mac_address}"
    )

    hostname = observed_device.get("hostname")

    create_payload = {
        "classroom_id": classroom_id,
        "mac_address": mac_address,
        "inventory_name": inventory_name,
        "hostname": hostname,
        "static_ip": static_ip,
        "row_index": row_index,
        "column_index": column_index,
        "is_pinned": True,
        "wan_protected": wan_protected,
        "is_non_pc": is_non_pc,
        "hidden_from_overview": hidden_from_overview,
        "veyon_bulk_protected": veyon_bulk_protected or is_non_pc,
        "wol_protected": wol_protected,
        "wan_allowed": True,
    }

    try:
        return await classroom_client.post_json(
            "/internal/devices",
            json=create_payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc


class AccountDeletionConfirmation(BaseModel):
    confirmed: Literal[True]


@app.delete("/api/admin/users/{account_id}")
@app.delete("/api/admin/workstations/{account_id}")
async def admin_delete_account(account_id: int, payload: AccountDeletionConfirmation,
    request: Request, authorization: str | None = Header(default=None)):
    principal = await get_current_principal(request, authorization)
    if not is_administrator(principal):
        raise HTTPException(403, "Удаление доступно только администраторам")
    kind = "workstations" if "/workstations/" in request.url.path else "users"
    try:
        return await auth_client.post_json(f"/internal/admin/{kind}/{account_id}/delete", json={"role": principal.role})
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.json().get("detail", "Не удалось удалить учётную запись")) from exc
    except httpx.RequestError as exc:
        raise HTTPException(503, "Сервис авторизации недоступен") from exc


@app.get("/api/admin/roles")
async def admin_list_roles(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_any_permission(
        principal,
        {
            PERMISSION_USERS_MANAGE_ADMIN,
            PERMISSION_USERS_MANAGE_LOWER,
            PERMISSION_WORKSTATIONS_MANAGE,
        },
    )

    try:
        return await auth_client.get_json("/internal/admin/roles")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.get("/api/admin/users")
async def admin_list_users(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_any_permission(
        principal,
        {PERMISSION_USERS_MANAGE_ADMIN, PERMISSION_USERS_MANAGE_LOWER},
    )

    try:
        users = await auth_client.get_json("/internal/admin/users")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    if not isinstance(users, list):
        raise HTTPException(status_code=502, detail="Invalid auth service response")

    return filter_manageable_users(principal, users)


@app.post("/api/admin/users")
async def admin_create_user(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    role = payload.get("role")

    if not isinstance(role, str):
        raise HTTPException(status_code=422, detail="role is required")

    require_user_role_management(principal, role)

    try:
        return await auth_client.post_json(
            "/internal/admin/users",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.patch("/api/admin/users/{user_id}")
async def admin_update_user(
    user_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_any_permission(principal, {PERMISSION_USERS_MANAGE_ADMIN, PERMISSION_USERS_MANAGE_LOWER})

    try:
        current_user = await auth_client.get_json(f"/internal/admin/users/{user_id}")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    current_role = current_user.get("role") if isinstance(current_user, dict) else None
    if not isinstance(current_role, str):
        raise HTTPException(status_code=502, detail="Invalid auth service response")

    require_user_role_management(principal, current_role)

    new_role = payload.get("role")
    if new_role is not None:
        if not isinstance(new_role, str):
            raise HTTPException(status_code=422, detail="role must be a string")
        require_user_role_management(principal, new_role)

    try:
        return await auth_client.patch_json(
            f"/internal/admin/users/{user_id}",
            json={**payload, "_actor_role": principal.role},
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/users/{user_id}/classrooms")
async def admin_update_user_classrooms(
    user_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_any_permission(principal, {PERMISSION_USERS_MANAGE_ADMIN, PERMISSION_USERS_MANAGE_LOWER})

    try:
        current_user = await auth_client.get_json(f"/internal/admin/users/{user_id}")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc

    current_role = current_user.get("role") if isinstance(current_user, dict) else None
    if not isinstance(current_role, str):
        raise HTTPException(status_code=502, detail="Invalid auth service response")

    require_user_role_management(principal, current_role)

    try:
        return await auth_client.post_json(
            f"/internal/admin/users/{user_id}/classrooms",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.get("/api/admin/workstations")
async def admin_list_workstations(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_workstation_management(principal)

    try:
        return await auth_client.get_json("/internal/admin/workstations")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/workstations")
async def admin_create_workstation(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_workstation_management(principal)
    ensure_workstation_payload_role(payload)

    try:
        return await auth_client.post_json(
            "/internal/admin/workstations",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.patch("/api/admin/workstations/{workstation_id}")
async def admin_update_workstation(
    workstation_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_workstation_management(principal)
    ensure_workstation_payload_role(payload)

    try:
        return await auth_client.patch_json(
            f"/internal/admin/workstations/{workstation_id}",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/workstations/{workstation_id}/classrooms")
async def admin_update_workstation_classrooms(
    workstation_id: int,
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_workstation_management(principal)

    try:
        return await auth_client.post_json(
            f"/internal/admin/workstations/{workstation_id}/classrooms",
            json=payload,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Auth service unavailable: {exc}",
        ) from exc


async def create_camera_session_response(
    classroom_id: int,
    camera: dict[str, Any],
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    principal: PrincipalResponse,
) -> dict[str, Any]:
    camera_id = camera.get("id")

    if not isinstance(camera_id, int):
        raise HTTPException(status_code=502, detail="Invalid classroom service response")

    quality = get_requested_camera_quality(payload, camera)
    source = await get_camera_source(classroom_id, camera_id, quality)
    rtsp_url = source["rtsp_url"]

    try:
        data = await camera_client.post_json(
            "/internal/camera/sessions",
            json={
                "owner": camera_session_owner(principal, classroom_id),
                "rtsp_url": rtsp_url,
                "quality": quality,
            },
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Camera service unavailable: {exc}",
        ) from exc

    if not isinstance(data, dict) or not isinstance(data.get("session_id"), str):
        raise HTTPException(status_code=502, detail="Invalid camera service response")

    session_id = data["session_id"]
    onvif = camera.get("onvif")
    if onvif and data.get("starting") is True:
        background_tasks.add_task(request_keyframe, onvif, quality, rtsp_url)

    return {
        "session_id": session_id,
        "expires_in_seconds": data.get("expires_in_seconds"),
    }



class OnvifCameraActionRequest(BaseModel):
    quality: str = Field(pattern=CAMERA_QUALITY_PATTERN)
    action: CameraAction
    light_on: bool | None = None


async def run_onvif_camera_control(
    classroom_id: int,
    camera_id: int,
    principal: PrincipalResponse,
    quality: str,
    action: CameraAction | None = None,
    light_on: bool | None = None,
) -> JSONResponse:
    if is_workstation_principal(principal):
        raise HTTPException(status_code=403, detail="Управление камерой доступно учётным записям пользователей.")
    can_save_home = is_administrator(principal)
    if action == "save_home" and not can_save_home:
        raise HTTPException(status_code=403, detail="Сохранять домашнюю позицию могут только администраторы.")
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    if not camera.get("is_enabled") or not camera.get("onvif"):
        raise HTTPException(status_code=404, detail="Камера ONVIF не найдена.")
    if quality not in get_camera_qualities(camera):
        raise HTTPException(status_code=422, detail="Поток камеры недоступен.")
    if action == "light" and light_on is None:
        raise HTTPException(status_code=422, detail="Укажите состояние подсветки.")
    try:
        info = await camera_control(camera, quality, action, light_on)
    except UnsupportedControl:
        raise HTTPException(status_code=409, detail="Камера не поддерживает это действие.") from None
    except ONVIF_ERRORS + (TimeoutError,):
        raise HTTPException(status_code=502, detail="Камера не ответила или отклонила команду ONVIF.") from None
    if not can_save_home:
        info = {**info, "save_home": False}
    return JSONResponse(info, headers={"Cache-Control": "no-store"})


@app.get("/api/classrooms/{classroom_id}/cameras/{camera_id}/control")
async def get_onvif_camera_controls(
    classroom_id: int,
    camera_id: int,
    quality: Annotated[str, Query(pattern=CAMERA_QUALITY_PATTERN)],
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    principal = await get_current_principal(request, authorization)
    return await run_onvif_camera_control(classroom_id, camera_id, principal, quality)


@app.post("/api/classrooms/{classroom_id}/cameras/{camera_id}/control")
async def send_onvif_camera_control(
    classroom_id: int,
    camera_id: int,
    payload: OnvifCameraActionRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    principal = await get_current_principal(request, authorization)
    return await run_onvif_camera_control(
        classroom_id, camera_id, principal, payload.quality, payload.action, payload.light_on,
    )


def get_camera_web_url(camera: dict[str, Any], rtsp_url: str) -> str:
    onvif = camera.get("onvif") or {}
    host = onvif.get("host") or urlsplit(rtsp_url).hostname
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]+", host):
        raise ValueError("Invalid camera host")
    if ":" in host:
        host = str(ipaddress.IPv6Address(host))
    port = onvif.get("port", 80)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid camera port")
    return f"http://{authority(host)}{f':{port}' if port != 80 else ''}/"


@app.get("/api/classrooms/{classroom_id}/cameras/{camera_id}/link")
async def get_classroom_camera_link(
    classroom_id: int,
    camera_id: int,
    quality: Annotated[str, Query(pattern=CAMERA_QUALITY_PATTERN)],
    kind: Literal["web", "rtsp"],
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    principal = await get_current_principal(request, authorization)
    if not is_administrator(principal):
        raise HTTPException(status_code=403, detail="Ссылки камеры доступны администраторам.")
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    if not camera.get("is_enabled") or quality not in get_camera_qualities(camera):
        raise HTTPException(status_code=404, detail="Выбранный поток камеры недоступен.")

    if kind == "rtsp" or not camera.get("onvif"):
        source = await get_camera_source(classroom_id, camera_id, quality)
        rtsp_url = source["rtsp_url"]
        if not rtsp_url.startswith(("rtsp://", "rtsps://")):
            raise HTTPException(status_code=422, detail="Камера не имеет корректной RTSP-ссылки.")
    else:
        rtsp_url = ""

    try:
        url = get_camera_web_url(camera, rtsp_url) if kind == "web" else rtsp_url
    except ValueError:
        raise HTTPException(status_code=422, detail="Не удалось определить адрес веб-интерфейса камеры.") from None
    return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})


@app.get("/api/classrooms/{classroom_id}/cameras/{camera_id}/info")
async def get_classroom_camera_info(
    classroom_id: int,
    camera_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    principal = await get_current_principal(request, authorization)
    if not is_administrator(principal):
        raise HTTPException(status_code=403, detail="Сведения о камере доступны администраторам.")
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    if not camera.get("is_enabled") or not camera.get("onvif"):
        raise HTTPException(status_code=404, detail="Камера ONVIF не найдена.")
    try:
        report = await collect_camera_info(camera)
    except ValueError:
        raise HTTPException(status_code=502, detail="Камера не вернула сведения ONVIF.") from None
    return JSONResponse(report, headers={"Cache-Control": "no-store"})


@app.get("/api/classrooms/{classroom_id}/cameras/{camera_id}/resolutions")
async def get_classroom_camera_resolutions(
    classroom_id: int,
    camera_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    principal = await get_current_principal(request, authorization)
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    if not camera.get("is_enabled"):
        raise HTTPException(status_code=404, detail="Camera not found")

    resolutions = get_camera_info(camera)["quality_resolutions"]
    if len(resolutions) < len(get_camera_qualities(camera)):
        resolutions = {**await discover_camera_resolutions(camera), **resolutions}
    return resolutions


_refreshing_cameras: dict[tuple[int, int], asyncio.Task[dict[str, Any]]] = {}


@app.post("/api/classrooms/{classroom_id}/cameras/{camera_id}/refresh-profiles")
async def refresh_camera_profiles(
    classroom_id: int,
    camera_id: int,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    principal = await get_current_principal(request, authorization)
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    if not camera.get("is_enabled") or not camera.get("onvif"):
        raise HTTPException(404, "ONVIF camera not found")
    key = (classroom_id, camera_id)
    task = _refreshing_cameras.get(key)
    if task is None:
        task = asyncio.create_task(_refresh_camera_profiles(classroom_id, camera_id, camera))
        _refreshing_cameras[key] = task
    # Closing one player must not cancel discovery for other viewers.
    return await asyncio.shield(task)


async def _refresh_camera_profiles(classroom_id: int, camera_id: int, camera: dict[str, Any]) -> dict[str, Any]:
    try:
        # Only use the saved connection. Discovery runs outside the database lock.
        profiles = await prepare_camera_payload(
            {"onvif": connection_fields(camera["onvif"])}, camera, force_refresh=True, require_complete=True,
        )
        if any(camera.get(key) != value for key, value in profiles.items()):
            camera = await classroom_client.patch_json(
                f"/internal/classrooms/{classroom_id}/cameras/{camera_id}",
                json={**profiles, "expected_updated_at": camera["updated_at"]},
            )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 409:
            raise HTTPException(502, "Не удалось обновить профили камеры") from exc
        camera = await get_camera_or_404(classroom_id, camera_id)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Сервис аудиторий недоступен") from exc
    finally:
        _refreshing_cameras.pop((classroom_id, camera_id), None)
    return camera_quality_info(camera)


@app.post("/api/classrooms/{classroom_id}/cameras/{camera_id}/session")
async def create_named_classroom_camera_session(
    classroom_id: int,
    camera_id: int,
    payload: dict[str, Any],
    request: Request,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    await ensure_classroom_access(principal, classroom_id)
    camera = await get_camera_or_404(classroom_id, camera_id)
    return await create_camera_session_response(classroom_id, camera, payload, background_tasks, principal)


def camera_session_owner(principal: PrincipalResponse, classroom_id: int) -> str:
    return f"{principal.principal_type}:{principal.id}:{classroom_id}"


class CameraOfferRequest(BaseModel):
    sdp: str = Field(min_length=1, max_length=65536)


async def camera_session_action(
    classroom_id: int,
    session_id: str,
    action: str,
    principal: PrincipalResponse,
    sdp: str | None = None,
) -> Any:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", session_id):
        raise HTTPException(404, "Сессия камеры завершена.")
    if action != "stop":
        await ensure_classroom_access(principal, classroom_id)
    body = {"owner": camera_session_owner(principal, classroom_id)}
    if sdp is not None:
        body["sdp"] = sdp
    try:
        return await camera_client.post_json(
            f"/internal/camera/sessions/{session_id}/{action}", json=body,
            timeout_seconds=40 if action == "offer" else 10,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(exc.response.status_code, exc.response.json().get("detail")) from None
    except httpx.HTTPError:
        raise HTTPException(502, "Сервис камер недоступен.") from None


@app.post("/api/classrooms/{classroom_id}/camera-sessions/{session_id}/offer")
async def offer_camera_session(
    classroom_id: int,
    session_id: str,
    payload: CameraOfferRequest,
    request: Request,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    principal = await get_current_principal(request, authorization)
    answer = await camera_session_action(classroom_id, session_id, "offer", principal, payload.sdp)
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


@app.post("/api/classrooms/{classroom_id}/camera-sessions/{session_id}/heartbeat", status_code=204)
async def renew_camera_session(
    classroom_id: int,
    session_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Response:
    principal = await get_current_principal(request, authorization)
    await camera_session_action(classroom_id, session_id, "heartbeat", principal)
    return Response(status_code=204)


@app.delete("/api/classrooms/{classroom_id}/camera-sessions/{session_id}", status_code=204)
async def stop_camera_session(
    classroom_id: int,
    session_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Response:
    principal = await get_current_principal(request, authorization)
    await camera_session_action(classroom_id, session_id, "stop", principal)
    return Response(status_code=204)


@app.get("/api/admin/maintenance/containers")
async def admin_get_maintenance_containers(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_maintenance_access(principal)

    try:
        return await maintenance_client.get_json("/internal/maintenance/containers")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Maintenance service unavailable: {exc}",
        ) from exc


@app.post("/api/admin/maintenance/containers/{container_id}/restart", status_code=202)
async def admin_restart_maintenance_container(
    container_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_maintenance_access(principal)
    try:
        return await maintenance_client.post_json(
            f"/internal/maintenance/containers/{container_id}/restart"
        )
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", exc.response.text)
        except (ValueError, AttributeError):
            detail = exc.response.text
        raise HTTPException(status_code=exc.response.status_code, detail=detail) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Maintenance service unavailable: {exc}") from exc


@app.get("/api/admin/maintenance/containers/{container_id}/logs")
async def admin_get_maintenance_container_logs(
    container_id: str,
    request: Request,
    tail: int | Literal["all"] = 100,
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_maintenance_access(principal)

    if tail not in {100, 1000, 10000, "all"}:
        raise HTTPException(status_code=422, detail="tail must be one of: 100, 1000, 10000, all")

    try:
        return await maintenance_client.get_json(
            f"/internal/maintenance/containers/{container_id}/logs?tail={tail}",
            timeout_seconds=120.0 if tail == "all" else 10.0,
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Maintenance service unavailable: {exc}",
        ) from exc


@app.get("/api/admin/maintenance/backups/database")
async def admin_download_database_backup(
    request: Request,
    authorization: str | None = Header(default=None),
) -> Response:
    principal = await get_current_principal(request, authorization)
    require_maintenance_access(principal)

    try:
        content, content_type, content_disposition = await maintenance_client.get_bytes(
            "/internal/maintenance/backups/database"
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Maintenance service unavailable: {exc}",
        ) from exc

    headers: dict[str, str] = {}
    if content_disposition:
        headers["Content-Disposition"] = content_disposition

    return Response(
        content=content,
        media_type=content_type or "application/octet-stream",
        headers=headers,
    )


@app.post("/api/admin/maintenance/backups/database")
async def admin_upload_database_backup(
    request: Request,
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> Any:
    principal = await get_current_principal(request, authorization)
    require_maintenance_access(principal)

    filename = file.filename or "backup.backup"
    content = await file.read()

    if not content:
        raise HTTPException(status_code=422, detail="Backup file is empty")

    try:
        return await maintenance_client.post_file(
            path="/internal/maintenance/backups/database",
            field_name="file",
            filename=filename,
            content=content,
            content_type=file.content_type or "application/octet-stream",
        )
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text,
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Maintenance service unavailable: {exc}",
        ) from exc


def get_default_build_info() -> dict[str, Any]:
    return {
        "git_commit_count": 0,
        "compose_build_number": 0,
        "version": "v 0.0",
        "built_at": None,
    }


@app.get("/api/build-info")
async def build_info() -> dict[str, Any]:
    try:
        data = json.loads(os.environ.get("CMNC_BUILD_INFO", ""))
    except json.JSONDecodeError:
        return get_default_build_info()

    if not isinstance(data, dict):
        return get_default_build_info()

    return data


def run() -> None:
    uvicorn.run(
        "cmnc_api_gateway.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        workers=1,
    )


if __name__ == "__main__":
    run()


from cmnc_api_gateway.veyon_routes import register_veyon_routes  # noqa: E402 - gateway definitions must exist first

from cmnc_api_gateway.command_routes import register_command_routes

from cmnc_api_gateway.demo_routes import register_demo_routes
from cmnc_api_gateway.ldap_routes import register_ldap_routes

register_command_routes(app)
register_demo_routes(app)
register_veyon_routes(app)
register_ldap_routes(app)
