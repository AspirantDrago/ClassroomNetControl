import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address, IPv6Address
from typing import Iterable, Literal

from pydantic import BaseModel
from fastapi import Depends, FastAPI, HTTPException, status
from jwt import InvalidTokenError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cmnc_auth_service.classroom_lifecycle import router as classroom_lifecycle_router, check_assignments
from cmnc_auth_service.bootstrap import ensure_bootstrap_superadmin
from cmnc_auth_service.db import async_session_maker, get_session
from cmnc_auth_service.models import ClassroomAccess, Role, User, Workstation
from cmnc_auth_service.schemas import (
    HealthResponse,
    LoginRequest,
    PrincipalClassroomsUpdateRequest,
    PrincipalResponse,
    ResolvePrincipalRequest,
    ResolvePrincipalResponse,
    AccountUpdateRequest,
    RoleResponse,
    TokenResponse,
    UserCreateRequest,
    UserResponse,
    UserUpdateRequest,
    WorkstationCreateRequest,
    WorkstationResponse,
    WorkstationUpdateRequest,
)
from cmnc_auth_service.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from cmnc_contracts.permissions import ROLE_WORKSTATION, get_permissions_for_role


PRESENCE_TOUCH_INTERVAL = timedelta(seconds=30)
ONLINE_THRESHOLD = timedelta(minutes=2)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with async_session_maker() as session:
        await ensure_bootstrap_superadmin(session)

    yield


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


app = FastAPI(
    telemetry={"logs": False},
    title="cmnc-auth-service",
    lifespan=lifespan,
)


app.include_router(classroom_lifecycle_router)


class AccountDeletionActor(BaseModel):
    role: Literal["admin", "superadmin"]


@app.post("/internal/admin/{kind}/{account_id}/delete")
async def delete_inactive_account(kind: Literal["users", "workstations"], account_id: int,
    payload: AccountDeletionActor, session: AsyncSession = Depends(get_session)):
    model = User if kind == "users" else Workstation
    query = select(model).where(model.id == account_id).with_for_update(of=model)
    if kind == "users":
        query = query.options(selectinload(User.role))
    account = (await session.execute(query)).scalar_one_or_none()
    if account is None:
        raise HTTPException(404, "Учётная запись не найдена")
    if kind == "users" and account.role.name in {"admin", "superadmin"} and payload.role != "superadmin":
        raise HTTPException(403, "Управление администраторами доступно только суперадминистратору")
    if account.is_active:
        raise HTTPException(409, "Сначала деактивируйте учётную запись")
    try:
        await session.execute(delete(model).where(model.id == account_id))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Удаление нарушает целостность связанных данных") from exc
    return {"deleted": True}


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        service="cmnc-auth-service",
        status="ok",
    )


@app.post("/internal/auth/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .where(User.username == payload.username)
    )
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    now = datetime.now(timezone.utc)
    user.last_login_at = now
    user.last_seen_at = now
    await session.commit()

    token = create_access_token(
        user_id=user.id,
        username=user.username,
        role_name=user.role.name,
    )

    return TokenResponse(access_token=token)


@app.post(
    "/internal/auth/resolve-principal",
    response_model=ResolvePrincipalResponse,
)
async def resolve_principal(
    payload: ResolvePrincipalRequest,
    session: AsyncSession = Depends(get_session),
) -> ResolvePrincipalResponse:
    if payload.bearer_token:
        principal = await resolve_user_by_token(
            token=payload.bearer_token,
            session=session,
        )

        if principal is not None:
            if payload.client_ip:
                await touch_workstation_by_ip(
                    client_ip=payload.client_ip,
                    session=session,
                )

            return ResolvePrincipalResponse(
                authenticated=True,
                principal=principal,
            )

    if payload.client_ip:
        principal = await resolve_workstation_by_ip(
            client_ip=payload.client_ip,
            session=session,
        )

        if principal is not None:
            return ResolvePrincipalResponse(
                authenticated=True,
                principal=principal,
            )

    return ResolvePrincipalResponse(
        authenticated=False,
        principal=None,
    )


@app.patch("/internal/auth/users/{user_id}/account", response_model=PrincipalResponse)
async def update_user_account(
    user_id: int,
    payload: AccountUpdateRequest,
    session: AsyncSession = Depends(get_session),
) -> PrincipalResponse:
    user = await load_user_or_404(user_id, session)

    if not user.is_active:
        raise HTTPException(status_code=404, detail="User not found")

    user.display_name = payload.display_name

    if payload.password is not None:
        user.password_hash = hash_password(payload.password)

    await session.commit()

    user = await load_user_or_404(user_id, session)

    classroom_ids = await get_user_classroom_ids(
        user_id=user.id,
        role=user.role,
        session=session,
    )

    return PrincipalResponse(
        principal_type="user",
        id=user.id,
        role=user.role.name,
        display_name=user.display_name,
        classroom_ids=classroom_ids,
        permissions=get_permissions_for_role(user.role.name),
    )


@app.get("/internal/admin/roles", response_model=list[RoleResponse])
async def list_roles(
    session: AsyncSession = Depends(get_session),
) -> list[RoleResponse]:
    result = await session.execute(select(Role).order_by(Role.name))
    return [RoleResponse(id=role.id, name=role.name) for role in result.scalars().all()]


@app.get("/internal/admin/users", response_model=list[UserResponse])
async def list_users(
    session: AsyncSession = Depends(get_session),
) -> list[UserResponse]:
    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .order_by(User.username)
    )
    users = list(result.scalars().all())

    return [await build_user_response(user, session) for user in users]


@app.get("/internal/admin/users/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: int,
    session: AsyncSession = Depends(get_session),
) -> UserResponse:
    user = await load_user_or_404(user_id, session)
    return await build_user_response(user, session)


@app.post("/internal/admin/users", response_model=UserResponse)
async def create_user(
    payload: UserCreateRequest,
    session: AsyncSession = Depends(get_session),
) -> UserResponse:
    role = await load_role_or_404(payload.role, session)

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        role_id=role.id,
        is_active=payload.is_active,
    )

    session.add(user)

    try:
        await session.flush()
        await replace_user_classroom_access(user.id, payload.classroom_ids, session)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="User with this username already exists or classroom access is duplicated",
        ) from exc

    user = await load_user_or_404(user.id, session)
    return await build_user_response(user, session)


@app.patch("/internal/admin/users/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    session: AsyncSession = Depends(get_session),
) -> UserResponse:
    await session.execute(select(User.id).where(User.id == user_id).with_for_update())
    user = await load_user_or_404(user_id, session)
    if payload.actor_role and payload.actor_role != "superadmin" and (
        user.role.name in {"admin", "superadmin"} or payload.role in {"admin", "superadmin"}
    ):
        raise HTTPException(403, "Управление администраторами доступно только суперадминистратору")

    if payload.username is not None:
        user.username = payload.username

    if payload.password is not None:
        user.password_hash = hash_password(payload.password)

    if payload.display_name is not None:
        user.display_name = payload.display_name

    if payload.role is not None:
        role = await load_role_or_404(payload.role, session)
        user.role_id = role.id

    if payload.is_active is not None:
        user.is_active = payload.is_active

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="User with this username already exists",
        ) from exc

    user = await load_user_or_404(user_id, session)
    return await build_user_response(user, session)


@app.post("/internal/admin/users/{user_id}/classrooms", response_model=UserResponse)
async def update_user_classrooms(
    user_id: int,
    payload: PrincipalClassroomsUpdateRequest,
    session: AsyncSession = Depends(get_session),
) -> UserResponse:
    user = await load_user_or_404(user_id, session)

    try:
        await replace_user_classroom_access(user.id, payload.classroom_ids, session)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Classroom access is duplicated",
        ) from exc

    user = await load_user_or_404(user_id, session)
    return await build_user_response(user, session)


@app.get("/internal/admin/workstations", response_model=list[WorkstationResponse])
async def list_workstations(
    session: AsyncSession = Depends(get_session),
) -> list[WorkstationResponse]:
    result = await session.execute(
        select(Workstation)
        .options(selectinload(Workstation.role))
        .order_by(Workstation.name)
    )
    workstations = list(result.scalars().all())

    return [await build_workstation_response(workstation, session) for workstation in workstations]


@app.get("/internal/admin/workstations/{workstation_id}", response_model=WorkstationResponse)
async def get_workstation(
    workstation_id: int,
    session: AsyncSession = Depends(get_session),
) -> WorkstationResponse:
    workstation = await load_workstation_or_404(workstation_id, session)
    return await build_workstation_response(workstation, session)


@app.post("/internal/admin/workstations", response_model=WorkstationResponse)
async def create_workstation(
    payload: WorkstationCreateRequest,
    session: AsyncSession = Depends(get_session),
) -> WorkstationResponse:
    role = await load_role_or_404(payload.role, session)

    workstation = Workstation(
        name=payload.name,
        ip_address=payload.ip_address,
        role_id=role.id,
        is_active=payload.is_active,
    )

    session.add(workstation)

    try:
        await session.flush()
        await replace_workstation_classroom_access(
            workstation.id,
            payload.classroom_ids,
            session,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Workstation with this IP address already exists or classroom access is duplicated",
        ) from exc

    workstation = await load_workstation_or_404(workstation.id, session)
    return await build_workstation_response(workstation, session)


@app.patch("/internal/admin/workstations/{workstation_id}", response_model=WorkstationResponse)
async def update_workstation(
    workstation_id: int,
    payload: WorkstationUpdateRequest,
    session: AsyncSession = Depends(get_session),
) -> WorkstationResponse:
    workstation = await load_workstation_or_404(workstation_id, session)

    if payload.name is not None:
        workstation.name = payload.name

    if payload.ip_address is not None:
        workstation.ip_address = payload.ip_address

    if payload.role is not None:
        role = await load_role_or_404(payload.role, session)
        workstation.role_id = role.id

    if payload.is_active is not None:
        workstation.is_active = payload.is_active

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Workstation with this IP address already exists",
        ) from exc

    workstation = await load_workstation_or_404(workstation_id, session)
    return await build_workstation_response(workstation, session)


@app.post(
    "/internal/admin/workstations/{workstation_id}/classrooms",
    response_model=WorkstationResponse,
)
async def update_workstation_classrooms(
    workstation_id: int,
    payload: PrincipalClassroomsUpdateRequest,
    session: AsyncSession = Depends(get_session),
) -> WorkstationResponse:
    workstation = await load_workstation_or_404(workstation_id, session)

    try:
        await replace_workstation_classroom_access(
            workstation.id,
            payload.classroom_ids,
            session,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Classroom access is duplicated",
        ) from exc

    workstation = await load_workstation_or_404(workstation_id, session)
    return await build_workstation_response(workstation, session)


async def resolve_user_by_token(
    token: str,
    session: AsyncSession,
) -> PrincipalResponse | None:
    try:
        token_payload = decode_access_token(token)
    except InvalidTokenError:
        return None

    user_id_raw = token_payload.get("sub")

    if not isinstance(user_id_raw, str) or not user_id_raw.isdigit():
        return None

    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .where(User.id == int(user_id_raw))
    )
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        return None

    await touch_user_presence(user, session)

    classroom_ids = await get_user_classroom_ids(
        user_id=user.id,
        role=user.role,
        session=session,
    )

    return PrincipalResponse(
        principal_type="user",
        id=user.id,
        role=user.role.name,
        display_name=user.display_name,
        classroom_ids=classroom_ids,
        permissions=get_permissions_for_role(user.role.name),
    )


async def resolve_workstation_by_ip(
    client_ip: str,
    session: AsyncSession,
) -> PrincipalResponse | None:
    result = await session.execute(
        select(Workstation)
        .options(selectinload(Workstation.role))
        .where(Workstation.ip_address == client_ip)
    )
    workstation = result.scalar_one_or_none()

    if workstation is None or not workstation.is_active:
        return None

    await touch_workstation_presence(workstation, session)

    classroom_ids = await get_workstation_classroom_ids(
        workstation_id=workstation.id,
        session=session,
    )

    return PrincipalResponse(
        principal_type="workstation",
        id=workstation.id,
        role=ROLE_WORKSTATION,
        display_name=workstation.name,
        classroom_ids=classroom_ids,
        permissions=get_permissions_for_role(ROLE_WORKSTATION),
    )


async def touch_user_presence(
    user: User,
    session: AsyncSession,
) -> None:
    now = datetime.now(timezone.utc)

    if not should_touch_presence(user.last_seen_at, now):
        return

    user.last_seen_at = now
    await session.commit()


async def touch_workstation_presence(
    workstation: Workstation,
    session: AsyncSession,
) -> None:
    now = datetime.now(timezone.utc)

    if not should_touch_presence(workstation.last_seen_at, now):
        return

    workstation.last_seen_at = now
    await session.commit()


async def touch_workstation_by_ip(
    client_ip: str,
    session: AsyncSession,
) -> None:
    result = await session.execute(
        select(Workstation).where(Workstation.ip_address == client_ip)
    )
    workstation = result.scalar_one_or_none()

    if workstation is None or not workstation.is_active:
        return

    await touch_workstation_presence(workstation, session)


def should_touch_presence(
    last_seen_at: datetime | None,
    now: datetime,
) -> bool:
    normalized_last_seen_at = normalize_datetime(last_seen_at)

    if normalized_last_seen_at is None:
        return True

    return now - normalized_last_seen_at >= PRESENCE_TOUCH_INTERVAL


def is_online(last_seen_at: datetime | None) -> bool:
    normalized_last_seen_at = normalize_datetime(last_seen_at)

    if normalized_last_seen_at is None:
        return False

    return datetime.now(timezone.utc) - normalized_last_seen_at <= ONLINE_THRESHOLD


def normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value


async def get_user_classroom_ids(
    user_id: int,
    role: Role,
    session: AsyncSession,
) -> list[int]:
    if role.name in {"superadmin", "admin", "moderator"}:
        return []

    result = await session.execute(
        select(ClassroomAccess.classroom_id)
        .where(ClassroomAccess.user_id == user_id)
        .order_by(ClassroomAccess.classroom_id)
    )

    return list(result.scalars().all())


async def get_workstation_classroom_ids(
    workstation_id: int,
    session: AsyncSession,
) -> list[int]:
    result = await session.execute(
        select(ClassroomAccess.classroom_id)
        .where(ClassroomAccess.workstation_id == workstation_id)
        .order_by(ClassroomAccess.classroom_id)
    )

    return list(result.scalars().all())


async def load_role_or_404(
    role_name: str,
    session: AsyncSession,
) -> Role:
    result = await session.execute(select(Role).where(Role.name == role_name))
    role = result.scalar_one_or_none()

    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")

    return role


async def load_user_or_404(
    user_id: int,
    session: AsyncSession,
) -> User:
    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .where(User.id == user_id)
    )
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    return user


async def load_workstation_or_404(
    workstation_id: int,
    session: AsyncSession,
) -> Workstation:
    result = await session.execute(
        select(Workstation)
        .options(selectinload(Workstation.role))
        .where(Workstation.id == workstation_id)
    )
    workstation = result.scalar_one_or_none()

    if workstation is None:
        raise HTTPException(status_code=404, detail="Workstation not found")

    return workstation


async def replace_user_classroom_access(
    user_id: int,
    classroom_ids: Iterable[int],
    session: AsyncSession,
) -> None:
    unique_classroom_ids = sorted(set(classroom_ids))
    await check_assignments(session, unique_classroom_ids)

    await session.execute(
        delete(ClassroomAccess).where(ClassroomAccess.user_id == user_id)
    )

    for classroom_id in unique_classroom_ids:
        session.add(
            ClassroomAccess(
                user_id=user_id,
                classroom_id=classroom_id,
            )
        )


async def replace_workstation_classroom_access(
    workstation_id: int,
    classroom_ids: Iterable[int],
    session: AsyncSession,
) -> None:
    unique_classroom_ids = sorted(set(classroom_ids))
    await check_assignments(session, unique_classroom_ids)

    await session.execute(
        delete(ClassroomAccess).where(ClassroomAccess.workstation_id == workstation_id)
    )

    for classroom_id in unique_classroom_ids:
        session.add(
            ClassroomAccess(
                workstation_id=workstation_id,
                classroom_id=classroom_id,
            )
        )


async def build_user_response(
    user: User,
    session: AsyncSession,
) -> UserResponse:
    classroom_ids = await get_user_classroom_ids(
        user_id=user.id,
        role=user.role,
        session=session,
    )

    return UserResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role.name,
        is_active=user.is_active,
        online=user.is_active and is_online(user.last_seen_at),
        classroom_ids=classroom_ids,
        created_at=user.created_at,
        updated_at=user.updated_at,
        last_login_at=user.last_login_at,
        last_seen_at=user.last_seen_at,
    )


async def build_workstation_response(
    workstation: Workstation,
    session: AsyncSession,
) -> WorkstationResponse:
    classroom_ids = await get_workstation_classroom_ids(
        workstation_id=workstation.id,
        session=session,
    )

    return WorkstationResponse(
        id=workstation.id,
        name=workstation.name,
        ip_address=workstation.ip_address,
        role=workstation.role.name,
        is_active=workstation.is_active,
        online=workstation.is_active and is_online(workstation.last_seen_at),
        classroom_ids=classroom_ids,
        created_at=workstation.created_at,
        updated_at=workstation.updated_at,
        last_seen_at=workstation.last_seen_at,
    )
