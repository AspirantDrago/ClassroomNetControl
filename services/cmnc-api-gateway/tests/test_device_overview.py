from unittest.mock import AsyncMock

import httpx
import pytest
from cmnc_api_gateway import main as gateway, veyon_routes
from cmnc_api_gateway.schemas import PrincipalResponse
from cmnc_contracts.permissions import PERMISSION_CLASSROOMS_READ_ALL


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "expected"), [
    ("admin", {"PC", "Camera", "Discovered"}),
    ("superadmin", {"PC", "Camera", "Discovered"}),
    ("moderator", {"PC"}),
    ("teacher", None),
    ("workstation", None),
])
async def test_overview_preserves_role_visibility_and_loads_each_router_once(monkeypatch, role, expected):
    principal = PrincipalResponse(principal_type="workstation" if role == "workstation" else "user",
                                  id=1, role=role, display_name="Test", classroom_ids=[],
                                  permissions=[PERMISSION_CLASSROOMS_READ_ALL])
    monkeypatch.setattr(gateway, "get_current_principal", AsyncMock(return_value=principal))
    snapshot = AsyncMock(return_value={"rooms": [
        {"classroom": {"id": 1, "router_id": 5, "name": "Lab", "subnet_cidr": "192.0.2.0/24"},
         "devices": [{"id": 1, "mac_address": "PC-MAC", "inventory_name": "PC", "wan_allowed": False,
                      "wan_protected": True, "veyon_bulk_protected": True, "wol_protected": True}]},
        {"classroom": {"id": 2, "router_id": 5, "name": "Service", "subnet_cidr": "192.0.3.0/24", "is_service": True},
         "devices": [{"id": 2, "mac_address": "CAM-MAC", "inventory_name": "Camera", "is_non_pc": True}]},
    ], "users": {"1": {"current_user_known": True, "current_user": "EXAMPLE\\student"}}})
    observed = AsyncMock(return_value={"devices": [
        {"id": 11, "mac_address": "PC-MAC", "active": True, "active_ip": "192.0.2.10"},
        {"id": 12, "mac_address": "CAM-MAC", "active": True, "active_ip": "192.0.3.10"},
        {"id": 13, "mac_address": "NEW-MAC", "active": False, "active_ip": "192.0.2.11", "hostname": "Discovered"},
    ]})
    monkeypatch.setattr(gateway.classroom_client, "get_json", snapshot)
    monkeypatch.setattr(gateway.inventory_client, "get_json", observed)
    locks = AsyncMock(return_value={1})
    monkeypatch.setattr(veyon_routes, "overview_screen_locks", locks)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway.app), base_url="http://test") as client:
        response = await client.get("/api/devices/overview")
    if expected is None:
        assert response.status_code == 403
        snapshot.assert_not_awaited()
        observed.assert_not_awaited()
        locks.assert_not_awaited()
    else:
        assert response.status_code == 200
        assert {row["name"] for row in response.json()} == expected
        pc = response.json()[0]
        assert pc["current_user_known"]
        assert all(pc[field] for field in ("powered_on", "wan_blocked", "screen_blocked", "wan_protected",
                                          "veyon_bulk_protected", "wol_protected"))
        locks.assert_awaited_once_with([1] if role == "moderator" else [1, 2])
        snapshot.assert_awaited_once_with("/internal/device-overview")
        observed.assert_awaited_once_with("/internal/routers/5/observed-devices")
