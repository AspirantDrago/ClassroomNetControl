from itertools import groupby
from typing import Literal

from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cmnc_contracts.events import WanPolicyChangedEvent
from cmnc_contracts.routing_keys import CLASSROOM_DEVICE_WAN_POLICY_CHANGED

from cmnc_contracts.camera_streams import camera_streams

from cmnc_classroom_service.classroom_deletion import verify_deletion_token
from cmnc_classroom_service.device_state_timing import get_device_state_times
from cmnc_classroom_service.user_history import current_users, stop_user_tracking
from cmnc_classroom_service.db import get_session
from cmnc_classroom_service.messaging import RabbitMqClient
from cmnc_classroom_service.models import Classroom, ClassroomCamera, Device
from cmnc_classroom_service.schemas import (
    BulkWanPolicyChangeResponse,
    ClassroomCameraCreate,
    ClassroomCameraOrder,
    ClassroomCameraRead,
    ClassroomCameraSnapshot,
    ClassroomCameraSourceResponse,
    ClassroomCameraUpdate,
    ClassroomCreate,
    ClassroomLayoutResponse,
    ClassroomOrder,
    ClassroomRead,
    ClassroomUpdate,
    DesiredBlocklistItem,
    DesiredBlocklistResponse,
    DeviceCreate,
    DevicePinRequest,
    DeviceRead,
    DeviceUpdate,
    HealthResponse,
    WanPolicyChangeResponse,
)
from cmnc_classroom_service.settings import settings

router = APIRouter()


def get_rabbitmq_client(request: Request) -> RabbitMqClient:
    rabbitmq_client = getattr(request.app.state, "rabbitmq_client", None)

    if rabbitmq_client is None:
        raise RuntimeError("RabbitMQ client is not initialized")

    return rabbitmq_client


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        service=settings.service_name,
        status="ok",
    )


@router.get("/internal/classrooms", response_model=list[ClassroomRead])
async def get_classrooms(
    session: AsyncSession = Depends(get_session),
    include_inactive: bool = False,
) -> list[ClassroomRead]:
    query = select(Classroom).order_by(Classroom.display_order, Classroom.id)
    if not include_inactive:
        query = query.where(Classroom.is_active.is_(True))
    result = await session.execute(query)
    classrooms = list(result.scalars().all())
    return [ClassroomRead.model_validate(classroom) for classroom in classrooms]


@router.get("/internal/device-overview")
async def device_overview(session: AsyncSession = Depends(get_session)):
    rows = await session.execute(
        select(Classroom, Device).outerjoin(Device, (Device.classroom_id == Classroom.id) & Device.is_pinned.is_(True))
        .where(Classroom.is_active.is_(True))
        .order_by(Classroom.display_order, Classroom.id, Device.inventory_name, Device.id)
    )
    rooms = {}
    device_ids = []
    for room, device in rows:
        entry = rooms.setdefault(room.id, {"classroom": ClassroomRead.model_validate(room), "devices": []})
        if device is not None:
            entry["devices"].append(DeviceRead.model_validate(device))
            device_ids.append(device.id)
    return {"rooms": list(rooms.values()), "users": await current_users(session, device_ids)}


@router.get("/internal/classrooms/{classroom_id}", response_model=ClassroomRead)
async def get_classroom(
    classroom_id: int,
    session: AsyncSession = Depends(get_session),
) -> ClassroomRead:
    classroom = await session.get(Classroom, classroom_id)

    if classroom is None or not classroom.is_active:
        raise HTTPException(status_code=404, detail="Classroom not found")

    return ClassroomRead.model_validate(classroom)


@router.get(
    "/internal/classrooms/{classroom_id}/layout",
    response_model=ClassroomLayoutResponse,
)
async def get_classroom_layout(
    classroom_id: int,
    session: AsyncSession = Depends(get_session),
) -> ClassroomLayoutResponse:
    classroom = await session.get(Classroom, classroom_id)

    if classroom is None:
        raise HTTPException(status_code=404, detail="Classroom not found")

    result = await session.execute(
        select(Device)
        .where(Device.classroom_id == classroom_id)
        .where(Device.is_pinned.is_(True))
        .order_by(Device.row_index, Device.column_index, Device.id)
    )
    devices = list(result.scalars().all())

    camera_result = await session.execute(
        select(ClassroomCamera)
        .where(ClassroomCamera.classroom_id == classroom_id)
        .order_by(ClassroomCamera.sort_order, ClassroomCamera.id)
    )
    cameras = list(camera_result.scalars().all())

    return ClassroomLayoutResponse(
        classroom=ClassroomRead.model_validate(classroom),
        devices=[DeviceRead.model_validate(device) for device in devices],
        device_state_times=await get_device_state_times(session, [device.id for device in devices]),
        device_users=await current_users(session, [device.id for device in devices]),
        cameras=[ClassroomCameraRead.model_validate(camera) for camera in cameras],
    )


def normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None

    normalized = value.strip()
    return normalized or None


def ensure_camera_has_valid_streams(
    *,
    rtsp_main_stream: str | None,
    rtsp_sub_stream: str | None,
    onvif: dict | None,
    default_quality: str,
    is_enabled: bool,
) -> str:
    streams = camera_streams(rtsp_main_stream, rtsp_sub_stream, onvif)
    if is_enabled and not streams:
        raise HTTPException(status_code=422, detail="Enabled camera must have at least one RTSP stream")
    if default_quality in streams:
        return default_quality
    return "sub" if "sub" in streams else next(iter(streams), "sub")


def get_camera_rtsp_stream(camera: ClassroomCamera, quality: str) -> str:
    streams = camera_streams(camera.rtsp_main_stream, camera.rtsp_sub_stream, camera.onvif)
    if quality not in streams:
        raise HTTPException(status_code=404, detail="Camera stream is not configured")
    return streams[quality]


async def get_camera_or_404(
    session: AsyncSession,
    classroom_id: int,
    camera_id: int,
) -> ClassroomCamera:
    camera = await session.get(ClassroomCamera, camera_id)

    if camera is None or camera.classroom_id != classroom_id:
        raise HTTPException(status_code=404, detail="Camera not found")

    return camera


@router.get(
    "/internal/classrooms/{classroom_id}/cameras",
    response_model=list[ClassroomCameraSnapshot],
)
async def get_classroom_cameras(
    classroom_id: int,
    session: AsyncSession = Depends(get_session),
) -> list[ClassroomCameraSnapshot]:
    await ensure_classroom_exists(session, classroom_id)

    cameras = await list_classroom_cameras(session, classroom_id)
    return [ClassroomCameraSnapshot.model_validate(camera) for camera in cameras]


async def list_classroom_cameras(session: AsyncSession, classroom_id: int) -> list[ClassroomCamera]:
    result = await session.scalars(
        select(ClassroomCamera)
        .where(ClassroomCamera.classroom_id == classroom_id)
        .order_by(ClassroomCamera.sort_order, ClassroomCamera.id)
    )
    return list(result)


async def assign_camera_order(
    session: AsyncSession, cameras: list[ClassroomCamera], positions: list[int],
) -> None:
    changed = [(camera, position) for camera, position in zip(cameras, positions, strict=True)
               if camera.sort_order != position]
    if not changed:
        return

    # The unique constraint applies during each update, including swaps.
    occupied = {camera.sort_order for camera in cameras} | set(positions)
    temporary = -1
    for camera, _ in changed:
        while temporary in occupied:
            temporary -= 1
        camera.sort_order = temporary
        temporary -= 1
    await session.flush()

    for camera, position in changed:
        camera.sort_order = position


@router.post(
    "/internal/classrooms/{classroom_id}/cameras/reorder",
    response_model=list[ClassroomCameraRead],
)
async def reorder_classroom_cameras(
    classroom_id: int,
    payload: ClassroomCameraOrder,
    session: AsyncSession = Depends(get_session),
) -> list[ClassroomCameraRead]:
    await ensure_classroom_exists(session, classroom_id, lock=True)
    cameras = await list_classroom_cameras(session, classroom_id)
    by_id = {camera.id: camera for camera in cameras}
    if len(payload.camera_ids) != len(by_id) or set(payload.camera_ids) != by_id.keys():
        raise HTTPException(409, "Список камер изменился. Обновите список и повторите перетаскивание.")

    positions = [camera.sort_order for camera in cameras]
    ordered = [by_id[camera_id] for camera_id in payload.camera_ids]
    await assign_camera_order(session, ordered, positions)
    result = [ClassroomCameraRead.model_validate(camera) for camera in ordered]
    await commit_or_409(session)
    return result


@router.post(
    "/internal/classrooms/{classroom_id}/cameras",
    response_model=ClassroomCameraRead,
    status_code=201,
)
async def create_classroom_camera(
    classroom_id: int,
    payload: ClassroomCameraCreate,
    session: AsyncSession = Depends(get_session),
) -> ClassroomCameraRead:
    await ensure_classroom_exists(session, classroom_id, lock=True)

    rtsp_main_stream = normalize_optional_text(payload.rtsp_main_stream)
    rtsp_sub_stream = normalize_optional_text(payload.rtsp_sub_stream)
    default_quality = ensure_camera_has_valid_streams(
        rtsp_main_stream=rtsp_main_stream,
        rtsp_sub_stream=rtsp_sub_stream,
        onvif=payload.onvif,
        default_quality=payload.default_quality,
        is_enabled=payload.is_enabled,
    )

    sort_order = payload.sort_order
    if sort_order is None:
        cameras = await list_classroom_cameras(session, classroom_id)
        if cameras and cameras[-1].sort_order == 2**31 - 1:
            await assign_camera_order(session, cameras, list(range(len(cameras))))
        sort_order = cameras[-1].sort_order + 1 if cameras else 0

    camera = ClassroomCamera(
        classroom_id=classroom_id,
        name=payload.name.strip(),
        sort_order=sort_order,
        is_enabled=payload.is_enabled,
        onvif=payload.onvif,
        rtsp_main_stream=rtsp_main_stream,
        rtsp_sub_stream=rtsp_sub_stream,
        default_quality=default_quality,
    )
    session.add(camera)

    await commit_or_409(
        session,
        detail="Camera with the same sort order already exists in classroom",
    )
    await session.refresh(camera)

    return ClassroomCameraRead.model_validate(camera)


@router.patch(
    "/internal/classrooms/{classroom_id}/cameras/{camera_id}",
    response_model=ClassroomCameraRead,
)
async def update_classroom_camera(
    classroom_id: int,
    camera_id: int,
    payload: ClassroomCameraUpdate,
    session: AsyncSession = Depends(get_session),
) -> ClassroomCameraRead:
    await ensure_classroom_exists(session, classroom_id, lock=True)
    camera = await get_camera_or_404(session, classroom_id, camera_id)
    if payload.expected_updated_at is not None and camera.updated_at != payload.expected_updated_at:
        raise HTTPException(409, "Camera settings changed during discovery")
    update_data = payload.model_dump(exclude_unset=True, exclude={"expected_updated_at"})

    if "name" in update_data and isinstance(update_data["name"], str):
        update_data["name"] = update_data["name"].strip()

    if "rtsp_main_stream" in update_data:
        update_data["rtsp_main_stream"] = normalize_optional_text(
            update_data["rtsp_main_stream"]
        )

    if "rtsp_sub_stream" in update_data:
        update_data["rtsp_sub_stream"] = normalize_optional_text(
            update_data["rtsp_sub_stream"]
        )

    final_main = update_data.get("rtsp_main_stream", camera.rtsp_main_stream)
    final_sub = update_data.get("rtsp_sub_stream", camera.rtsp_sub_stream)
    final_quality = update_data.get("default_quality", camera.default_quality)
    final_enabled = update_data.get("is_enabled", camera.is_enabled)

    update_data["default_quality"] = ensure_camera_has_valid_streams(
        rtsp_main_stream=final_main,
        rtsp_sub_stream=final_sub,
        onvif=update_data.get("onvif", camera.onvif),
        default_quality=final_quality,
        is_enabled=final_enabled,
    )

    for field_name, value in update_data.items():
        setattr(camera, field_name, value)

    await commit_or_409(
        session,
        detail="Camera update violates database constraints",
    )
    await session.refresh(camera)

    return ClassroomCameraRead.model_validate(camera)


@router.delete(
    "/internal/classrooms/{classroom_id}/cameras/{camera_id}",
    status_code=204,
)
async def delete_classroom_camera(
    classroom_id: int,
    camera_id: int,
    session: AsyncSession = Depends(get_session),
) -> Response:
    await ensure_classroom_exists(session, classroom_id, lock=True)
    camera = await get_camera_or_404(session, classroom_id, camera_id)
    await session.delete(camera)
    await session.commit()
    return Response(status_code=204)


@router.get(
    "/internal/classrooms/{classroom_id}/cameras/{camera_id}/source",
    response_model=ClassroomCameraSourceResponse,
)
async def get_classroom_camera_source(
    classroom_id: int,
    camera_id: int,
    quality: str,
    session: AsyncSession = Depends(get_session),
) -> ClassroomCameraSourceResponse:
    camera = await get_camera_or_404(session, classroom_id, camera_id)

    if not camera.is_enabled:
        raise HTTPException(status_code=404, detail="Camera not found")

    rtsp_url = get_camera_rtsp_stream(camera, quality)

    return ClassroomCameraSourceResponse(
        camera_id=camera.id,
        classroom_id=camera.classroom_id,
        quality=quality,
        rtsp_url=rtsp_url,
    )


@router.get(
    "/internal/devices/{device_id}",
    response_model=DeviceRead,
)
async def get_device(
    device_id: int,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    device = await session.get(Device, device_id)

    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    return DeviceRead.model_validate(device)


@router.post(
    "/internal/devices/{device_id}/wan/block",
    response_model=WanPolicyChangeResponse,
)
async def block_device_wan(
    device_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> WanPolicyChangeResponse:
    return await set_device_wan_state(
        session=session,
        rabbitmq_client=get_rabbitmq_client(request),
        device_id=device_id,
        wan_allowed=False,
    )


@router.post(
    "/internal/devices/{device_id}/wan/allow",
    response_model=WanPolicyChangeResponse,
)
async def allow_device_wan(
    device_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> WanPolicyChangeResponse:
    return await set_device_wan_state(
        session=session,
        rabbitmq_client=get_rabbitmq_client(request),
        device_id=device_id,
        wan_allowed=True,
    )


async def set_device_wan_state(
    session: AsyncSession,
    rabbitmq_client: RabbitMqClient,
    device_id: int,
    wan_allowed: bool,
) -> WanPolicyChangeResponse:
    device = await session.get(Device, device_id, with_for_update=True)

    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    classroom = await ensure_classroom_exists(session, device.classroom_id)

    if wan_allowed is False:
        if device.wan_protected:
            raise HTTPException(
                status_code=409,
                detail="Device is protected from WAN blocking.",
            )

        if not device.is_pinned:
            raise HTTPException(
                status_code=409,
                detail="Device is not pinned. WAN blocking is allowed only for pinned devices.",
            )

        if device.static_ip is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Device has no static IP. WAN blocking is allowed only "
                    "for pinned devices with static IP."
                ),
            )

    if device.wan_allowed != wan_allowed:
        device.wan_allowed = wan_allowed
        device.policy_generation += 1

    device.sync_status = "pending"
    device.sync_error = None

    await session.commit()
    await session.refresh(device)

    event = WanPolicyChangedEvent(
        router_id=classroom.router_id,
        classroom_id=device.classroom_id,
        device_id=device.id,
        policy_generation=device.policy_generation,
        wan_allowed=device.wan_allowed,
        changed_by_user_id=None,
    )

    await rabbitmq_client.publish_event(
        event=event,
        routing_key=CLASSROOM_DEVICE_WAN_POLICY_CHANGED,
    )

    return WanPolicyChangeResponse(
        device_id=device.id,
        wan_allowed=device.wan_allowed,
        policy_generation=device.policy_generation,
        sync_status=device.sync_status,
    )


@router.post(
    "/internal/classrooms/{classroom_id}/wan/block-all",
    response_model=BulkWanPolicyChangeResponse,
)
async def block_classroom_wan(
    classroom_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> BulkWanPolicyChangeResponse:
    return await set_classroom_wan_state(
        session=session,
        rabbitmq_client=get_rabbitmq_client(request),
        classroom_id=classroom_id,
        wan_allowed=False,
    )


@router.post(
    "/internal/classrooms/{classroom_id}/wan/allow-all",
    response_model=BulkWanPolicyChangeResponse,
)
async def allow_classroom_wan(
    classroom_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> BulkWanPolicyChangeResponse:
    return await set_classroom_wan_state(
        session=session,
        rabbitmq_client=get_rabbitmq_client(request),
        classroom_id=classroom_id,
        wan_allowed=True,
    )


async def set_classroom_wan_state(
    session: AsyncSession,
    rabbitmq_client: RabbitMqClient,
    classroom_id: int,
    wan_allowed: bool,
) -> BulkWanPolicyChangeResponse:
    classroom = await ensure_classroom_exists(session, classroom_id)

    result = await session.execute(
        select(Device)
        .where(Device.classroom_id == classroom_id)
        .where(Device.is_pinned.is_(True))
        .where(Device.wan_protected.is_(False))
        .where(Device.is_non_pc.is_(False))
        .order_by(Device.id)
        .with_for_update()
    )
    devices = list(result.scalars().all())

    changed_count = 0
    queued_devices: list[Device] = []

    for device in devices:
        if device.wan_allowed != wan_allowed:
            device.wan_allowed = wan_allowed
            device.policy_generation += 1
            changed_count += 1
            device.sync_status = "pending"
            device.sync_error = None
            queued_devices.append(device)
            continue

        if device.sync_status != "applied":
            device.sync_status = "pending"
            device.sync_error = None
            queued_devices.append(device)

    policy_generation = max(
        (device.policy_generation for device in devices),
        default=0,
    )

    await session.commit()

    if queued_devices:
        event_device = queued_devices[0]
        event = WanPolicyChangedEvent(
            router_id=classroom.router_id,
            classroom_id=classroom_id,
            device_id=event_device.id,
            policy_generation=policy_generation,
            wan_allowed=wan_allowed,
            changed_by_user_id=None,
        )

        await rabbitmq_client.publish_event(
            event=event,
            routing_key=CLASSROOM_DEVICE_WAN_POLICY_CHANGED,
        )

    return BulkWanPolicyChangeResponse(
        classroom_id=classroom_id,
        wan_allowed=wan_allowed,
        affected_count=len(devices),
        changed_count=changed_count,
        queued_count=len(queued_devices),
        device_ids=[device.id for device in devices],
        policy_generation=policy_generation,
        sync_status="pending" if queued_devices else "applied",
    )


@router.get(
    "/internal/routers/{router_id}/desired-blocklist",
    response_model=DesiredBlocklistResponse,
)
async def get_desired_blocklist(
    router_id: int,
    session: AsyncSession = Depends(get_session),
) -> DesiredBlocklistResponse:
    # Read state and per-device versions in one consistent SQL snapshot.
    result = await session.execute(
        select(Device)
        .join(Classroom, Classroom.id == Device.classroom_id)
        .where(Classroom.router_id == router_id)
        .order_by(Device.id)
    )
    devices = list(result.scalars().all())
    policy_generation = max((device.policy_generation for device in devices), default=0)
    blocked_devices = [device for device in devices
                       if not device.wan_allowed and device.is_pinned and device.static_ip is not None]

    blocked = [
        DesiredBlocklistItem(
            device_id=device.id,
            mac_address=device.mac_address,
            ip_address=device.static_ip or "",
            comment=(
                f"managed-by=cmnc; "
                f"router-id={router_id}; "
                f"device-id={device.id}; "
                f"mac={device.mac_address}; "
                f"generation={device.policy_generation}"
            ),
        )
        for device in blocked_devices
    ]

    return DesiredBlocklistResponse(
        router_id=router_id,
        policy_generation=policy_generation,
        device_generations={device.id: device.policy_generation for device in devices},
        address_list_name=settings.managed_address_list_name,
        blocked=blocked,
    )


def normalize_mac_address(mac_address: str) -> str:
    return mac_address.strip().upper()


async def ensure_classroom_exists(
    session: AsyncSession,
    classroom_id: int,
    *,
    lock: bool = False,
) -> Classroom:
    classroom = await session.get(Classroom, classroom_id, with_for_update=lock)

    if classroom is None:
        raise HTTPException(status_code=404, detail="Classroom not found")

    return classroom


async def commit_or_409(
    session: AsyncSession,
    detail: str = "Database constraint violation",
) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=detail) from exc


@router.post("/internal/classrooms/reorder", response_model=list[ClassroomRead])
async def reorder_classrooms(
    payload: ClassroomOrder,
    session: AsyncSession = Depends(get_session),
) -> list[ClassroomRead]:
    # Lock rows in primary-key order before assigning positions in display order.
    result = await session.scalars(select(Classroom).order_by(Classroom.id).with_for_update())
    all_classrooms = sorted(result, key=lambda room: (room.display_order, room.id))
    visible = {room.id: room for room in all_classrooms if payload.include_inactive or room.is_active}
    if len(payload.ids) != len(visible) or set(payload.ids) != visible.keys():
        raise HTTPException(409, "Список аудиторий изменился. Обновите страницу и повторите перетаскивание.")

    reordered = [visible[room_id] for room_id in payload.ids]
    replacements = iter(reordered)
    for position, room in enumerate(all_classrooms, start=1):
        # Keep hidden classrooms in their original slots.
        target = next(replacements) if room.id in visible else room
        target.display_order = position

    response = [ClassroomRead.model_validate(room) for room in reordered]
    await commit_or_409(session)
    return response


@router.post(
    "/internal/classrooms",
    response_model=ClassroomRead,
    status_code=201,
)
async def create_classroom(
    payload: ClassroomCreate,
    session: AsyncSession = Depends(get_session),
) -> ClassroomRead:
    display_order = payload.display_order
    if display_order is None:
        await session.execute(select(Classroom.id).order_by(Classroom.id).with_for_update())
        last_order = await session.scalar(select(func.max(Classroom.display_order)))
        display_order = (last_order or 0) + 1
    classroom = Classroom(
        router_id=payload.router_id,
        name=payload.name,
        subnet_cidr=payload.subnet_cidr,
        vlan_id=payload.vlan_id,
        display_order=display_order,
        is_active=payload.is_active,
        is_service=payload.is_service,
    )

    session.add(classroom)

    await commit_or_409(
        session,
        detail="Classroom with the same unique fields already exists",
    )
    await session.refresh(classroom)

    return ClassroomRead.model_validate(classroom)


@router.patch(
    "/internal/classrooms/{classroom_id}",
    response_model=ClassroomRead,
)
async def update_classroom(
    classroom_id: int,
    payload: ClassroomUpdate,
    session: AsyncSession = Depends(get_session),
) -> ClassroomRead:
    classroom = await session.get(Classroom, classroom_id)

    if classroom is None:
        raise HTTPException(status_code=404, detail="Classroom not found")

    update_data = payload.model_dump(exclude_unset=True)

    if update_data.get("router_id") is None and "router_id" in update_data:
        raise HTTPException(status_code=422, detail="router_id cannot be null")

    for field_name, value in update_data.items():
        setattr(classroom, field_name, value)

    await commit_or_409(
        session,
        detail="Classroom update violates database constraints",
    )
    await session.refresh(classroom)

    return ClassroomRead.model_validate(classroom)


class ClassroomDeletionRequest(BaseModel):
    token: str


@router.delete("/internal/classrooms/{classroom_id}")
async def delete_classroom(
    classroom_id: int,
    payload: ClassroomDeletionRequest,
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(select(Classroom).where(Classroom.id == classroom_id).with_for_update())
    classroom = result.scalar_one_or_none()
    if classroom is None:
        raise HTTPException(404, "Аудитория не найдена")
    if classroom.is_active:
        raise HTTPException(409, "Сначала деактивируйте аудиторию")
    for model, label in ((Device, "устройства"), (ClassroomCamera, "камеры")):
        if (await session.execute(select(model.id).where(model.classroom_id == classroom_id).limit(1))).first():
            raise HTTPException(409, f"Нельзя удалить аудиторию: с ней связаны {label}. Сначала удалите или перенесите их.")
    # Check after obtaining the row lock, so a delayed old attempt cannot
    # outlive a newer reservation or successful activation.
    await verify_deletion_token(classroom_id, payload.token)
    await session.execute(delete(Classroom).where(Classroom.id == classroom_id))
    await commit_or_409(session, detail="Удаление нарушает целостность связанных данных")
    return {"deleted": True}


@router.post(
    "/internal/devices",
    response_model=DeviceRead,
    status_code=201,
)
async def create_device(
    payload: DeviceCreate,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    await ensure_classroom_exists(session, payload.classroom_id)

    normalized_mac = normalize_mac_address(payload.mac_address)

    existing_result = await session.execute(
        select(Device).where(Device.mac_address == normalized_mac)
    )
    existing_device = existing_result.scalar_one_or_none()

    if existing_device is not None:
        if existing_device.is_pinned:
            raise HTTPException(
                status_code=409,
                detail="Device with the same MAC already exists",
            )

        if not payload.is_pinned:
            raise HTTPException(
                status_code=409,
                detail="Device with the same MAC already exists",
            )

        existing_device.classroom_id = payload.classroom_id
        existing_device.inventory_name = payload.inventory_name
        existing_device.hostname = payload.hostname
        existing_device.static_ip = payload.static_ip
        existing_device.row_index = payload.row_index
        existing_device.column_index = payload.column_index
        existing_device.is_pinned = True
        existing_device.wan_allowed = True if payload.wan_protected else payload.wan_allowed
        existing_device.wan_protected = payload.wan_protected
        existing_device.is_non_pc = payload.is_non_pc
        existing_device.hidden_from_overview = payload.hidden_from_overview
        existing_device.veyon_bulk_protected = payload.veyon_bulk_protected or payload.is_non_pc
        existing_device.wol_protected = payload.wol_protected
        existing_device.sync_status = "applied"
        existing_device.sync_error = None

        await commit_or_409(
            session,
            detail="Device with the same grid position already exists",
        )
        await session.refresh(existing_device)

        return DeviceRead.model_validate(existing_device)

    device = Device(
        classroom_id=payload.classroom_id,
        mac_address=normalized_mac,
        inventory_name=payload.inventory_name,
        hostname=payload.hostname,
        static_ip=payload.static_ip,
        row_index=payload.row_index,
        column_index=payload.column_index,
        is_pinned=payload.is_pinned,
        wan_allowed=True if payload.wan_protected else payload.wan_allowed,
        wan_protected=payload.wan_protected,
        is_non_pc=payload.is_non_pc,
        hidden_from_overview=payload.hidden_from_overview,
        veyon_bulk_protected=payload.veyon_bulk_protected or payload.is_non_pc,
        wol_protected=payload.wol_protected,
        sync_status="applied",
        sync_error=None,
    )

    session.add(device)

    await commit_or_409(
        session,
        detail="Device with the same MAC or grid position already exists",
    )
    await session.refresh(device)

    return DeviceRead.model_validate(device)


class DeviceGridEdge(BaseModel):
    edge: Literal["top", "bottom", "left", "right"]
    lane: int = Field(ge=1)


@router.post("/internal/classrooms/{classroom_id}/devices/{device_id}/grid-edge", response_model=DeviceRead)
async def place_device_at_grid_edge(
    classroom_id: int,
    device_id: int,
    payload: DeviceGridEdge,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    await ensure_classroom_exists(session, classroom_id, lock=True)
    devices = list(await session.scalars(
        select(Device).where(Device.classroom_id == classroom_id, Device.is_pinned.is_(True))
        .order_by(Device.id).with_for_update()
    ))
    source = next((device for device in devices if device.id == device_id), None)
    if source is None:
        raise HTTPException(404, "Закреплённое устройство не найдено в аудитории")

    positioned = [device for device in devices if (device.row_index or 0) > 0 and (device.column_index or 0) > 0]
    last_row = max((device.row_index for device in positioned), default=0)
    last_column = max((device.column_index for device in positioned), default=0)
    horizontal = payload.edge in {"top", "bottom"}
    if payload.lane > max(1, last_column if horizontal else last_row):
        raise HTTPException(409, "Размер сетки изменился. Обновите аудиторию и повторите перенос.")

    try:
        if payload.edge in {"top", "left"}:
            field = "row_index" if horizontal else "column_index"
            source.row_index = source.column_index = None
            await session.flush()
            # Shift from the far edge first so every destination is clear before updating its occupants.
            others = [device for device in devices if device is not source and (getattr(device, field) or 0) > 0]
            others.sort(key=lambda device: getattr(device, field), reverse=True)
            for position, occupants in groupby(others, key=lambda device: getattr(device, field)):
                for device in occupants:
                    setattr(device, field, position + 1)
                await session.flush()

        source.row_index = (1 if payload.edge == "top" else last_row + 1) if horizontal else payload.lane
        source.column_index = payload.lane if horizontal else (1 if payload.edge == "left" else last_column + 1)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Не удалось изменить сетку: одна из ячеек уже занята") from exc

    await session.refresh(source)
    return DeviceRead.model_validate(source)


@router.patch(
    "/internal/devices/{device_id}",
    response_model=DeviceRead,
)
async def update_device(
    device_id: int,
    payload: DeviceUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    device = await session.get(Device, device_id, with_for_update=True)

    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    update_data = payload.model_dump(exclude_unset=True)

    if "classroom_id" in update_data and update_data["classroom_id"] is not None:
        await ensure_classroom_exists(session, update_data["classroom_id"])

    if "mac_address" in update_data and update_data["mac_address"] is not None:
        update_data["mac_address"] = normalize_mac_address(update_data["mac_address"])

    policy_fields = {"classroom_id", "mac_address", "static_ip", "is_pinned", "wan_protected"}
    should_publish_policy_event = any(
        field in policy_fields and getattr(device, field) != value
        for field, value in update_data.items()
    )

    if update_data.get("wan_protected") is True and device.wan_allowed is False:
        device.wan_allowed = True
        should_publish_policy_event = True

    if should_publish_policy_event:
        device.policy_generation += 1
        device.sync_status = "pending"
        device.sync_error = None

    for field_name, value in update_data.items():
        setattr(device, field_name, value)

    if device.is_non_pc:
        device.veyon_bulk_protected = True
        await stop_user_tracking(session, device.id)

    await commit_or_409(
        session,
        detail="Device update violates MAC or grid position constraints",
    )
    await session.refresh(device)

    if should_publish_policy_event:
        classroom = await ensure_classroom_exists(session, device.classroom_id)
        event = WanPolicyChangedEvent(
            router_id=classroom.router_id,
            classroom_id=device.classroom_id,
            device_id=device.id,
            policy_generation=device.policy_generation,
            wan_allowed=device.wan_allowed,
            changed_by_user_id=None,
        )

        await get_rabbitmq_client(request).publish_event(
            event=event,
            routing_key=CLASSROOM_DEVICE_WAN_POLICY_CHANGED,
        )

    return DeviceRead.model_validate(device)


@router.post(
    "/internal/devices/{device_id}/pin",
    response_model=DeviceRead,
)
async def pin_device(
    device_id: int,
    payload: DevicePinRequest,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    await ensure_classroom_exists(session, payload.classroom_id)

    device = await session.get(Device, device_id, with_for_update=True)

    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    device.classroom_id = payload.classroom_id
    device.inventory_name = payload.inventory_name
    device.hostname = payload.hostname
    device.static_ip = payload.static_ip
    device.row_index = payload.row_index
    device.column_index = payload.column_index
    device.policy_generation += 1
    device.is_pinned = True
    device.is_non_pc = payload.is_non_pc
    device.hidden_from_overview = payload.hidden_from_overview
    device.veyon_bulk_protected = payload.veyon_bulk_protected or payload.is_non_pc
    device.wol_protected = payload.wol_protected

    await commit_or_409(
        session,
        detail="Pinning device violates grid position constraints",
    )
    await session.refresh(device)

    return DeviceRead.model_validate(device)


@router.post(
    "/internal/devices/{device_id}/unpin",
    response_model=DeviceRead,
)
async def unpin_device(
    device_id: int,
    session: AsyncSession = Depends(get_session),
) -> DeviceRead:
    device = await session.get(Device, device_id, with_for_update=True)

    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    if device.wan_allowed is False:
        raise HTTPException(
            status_code=409,
            detail="Cannot unpin device while WAN is blocked. Allow WAN first.",
        )

    device.policy_generation += 1
    device.is_pinned = False
    device.row_index = None
    device.column_index = None
    device.static_ip = None
    device.wan_protected = False
    device.sync_status = "applied"
    device.sync_error = None

    await commit_or_409(
        session,
        detail="Unpin device failed",
    )
    await session.refresh(device)

    return DeviceRead.model_validate(device)
