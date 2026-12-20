from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    service: str
    status: str


class DashboardDevice(BaseModel):
    id: int
    classroom_id: int
    mac_address: str
    inventory_name: str
    hostname: str | None
    static_ip: str | None
    active_ip: str | None = None
    observed_hostname: str | None = None
    row_index: int | None
    column_index: int | None
    is_pinned: bool
    wan_allowed: bool
    wan_protected: bool
    veyon_bulk_protected: bool = False
    wol_protected: bool = False
    is_non_pc: bool = False
    hidden_from_overview: bool = False
    policy_generation: int
    sync_status: str
    sync_error: str | None
    online: bool = False
    last_seen_at: datetime | None = None
    wan_state_since: datetime | None = None
    online_state_since: datetime | None = None
    current_user_known: bool = False
    current_user: str | None = None
    screen_mode: Literal['screen-lock', 'demo-fullscreen', 'demo-window'] | None = None


class DeviceOverviewRow(BaseModel):
    id: int
    classroom_id: int
    classroom_name: str
    name: str
    hostname: str | None = None
    mac_address: str
    ip: str | None = None
    online: bool
    current_user_known: bool = False
    current_user: str | None = None
    last_seen_at: datetime | None = None
    kind: Literal["pc", "non-pc", "observed"]
    powered_on: bool = False
    wan_blocked: bool | None = None
    screen_blocked: bool | None = None
    wan_protected: bool = False
    veyon_bulk_protected: bool = False
    wol_protected: bool = False


class DynamicDevice(BaseModel):
    id: int
    router_id: int
    mac_address: str
    active_ip: str | None
    hostname: str | None
    dynamic: bool | None
    active: bool
    last_seen_at: datetime | None
    raw: dict[str, Any]


class ClassroomCameraResponse(BaseModel):
    id: int | None = None
    name: str = "Камера"
    enabled: bool
    qualities: list[str]
    quality_resolutions: dict[str, str] = Field(default_factory=dict)
    onvif: bool = False
    default_quality: str = "sub"


class ClassroomDashboardResponse(BaseModel):
    veyon_configured: bool = False
    veyon_configuration_stale: bool = True
    classroom: dict[str, Any]
    devices: list[DashboardDevice]
    dynamic_devices: list[DynamicDevice]
    cameras: list[ClassroomCameraResponse]


class PinObservedDeviceRequest(BaseModel):
    mac_address: str = Field(min_length=1, max_length=32)
    inventory_name: str | None = Field(default=None, min_length=1, max_length=255)
    row_index: int | None = None
    column_index: int | None = None
    hostname: str | None = None
    wan_protected: bool = False
    veyon_bulk_protected: bool = False
    wol_protected: bool = False
    is_non_pc: bool = False


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str


class PrincipalResponse(BaseModel):
    principal_type: str
    id: int
    role: str
    display_name: str
    classroom_ids: list[int]
    permissions: list[str]


class ResolvePrincipalResponse(BaseModel):
    authenticated: bool
    principal: PrincipalResponse | None = None
