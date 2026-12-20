from unittest.mock import AsyncMock

import httpx
import pytest
from cmnc_api_gateway import main as gateway
from cmnc_api_gateway import veyon_routes
from cmnc_api_gateway.schemas import PrincipalResponse
from cmnc_contracts.permissions import PERMISSION_CLASSROOMS_READ_ALL
from cmnc_contracts.veyon_actions import DeviceAction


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
         "devices": [{"id": 1, "mac_address": "PC-MAC", "inventory_name": "PC", "wan_allowed": False, "hostname": "Saved-PC",
                      "wan_protected": True, "veyon_bulk_protected": True, "wol_protected": True},
                     {"id": 6, "mac_address": "HIDDEN-MAC", "inventory_name": "Hidden", "hidden_from_overview": True}]},
        {"classroom": {"id": 2, "router_id": 5, "name": "Service", "subnet_cidr": "192.0.3.0/24", "is_service": True},
         "devices": [{"id": 2, "mac_address": "CAM-MAC", "inventory_name": "Camera", "is_non_pc": True}]},
    ], "users": {"1": {"current_user_known": True, "current_user": "EXAMPLE\\student"}}})
    observed = AsyncMock(return_value={"devices": [
        {"id": 11, "mac_address": "PC-MAC", "active": True, "active_ip": "192.0.2.10", "hostname": "MikroTik-PC"},
        {"id": 12, "mac_address": "CAM-MAC", "active": True, "active_ip": "192.0.3.10"},
        {"id": 16, "mac_address": "HIDDEN-MAC", "active": True, "active_ip": "192.0.2.16", "hostname": "Hidden"},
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
        assert pc["hostname"] == "MikroTik-PC"
        assert pc["current_user_known"]
        assert all(pc[field] for field in ("powered_on", "wan_blocked", "screen_blocked", "wan_protected",
                                          "veyon_bulk_protected", "wol_protected"))
        locks.assert_awaited_once_with([1] if role == "moderator" else [1, 2])
        snapshot.assert_awaited_once_with("/internal/device-overview")
        observed.assert_awaited_once_with("/internal/routers/5/observed-devices")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["wake", "power-down", {"action": "message", "text": "Test message"}])
async def test_overview_power_checks_device_protection_and_room_visibility(monkeypatch, action):
    principal = PrincipalResponse(principal_type="user", id=1, role="moderator", display_name="Test",
                                  classroom_ids=[], permissions=[PERMISSION_CLASSROOMS_READ_ALL])
    monkeypatch.setattr(gateway, "get_current_principal", AsyncMock(return_value=principal))
    entries = [
        {"classroom": {"id": 1, "router_id": 1, "subnet_cidr": "192.0.2.0/24"},
         "devices": [{"id": 1}, {"id": 2, "wol_protected": True, "veyon_bulk_protected": True}]},
        {"classroom": {"id": 2, "router_id": 1, "subnet_cidr": "192.0.3.0/24"},
         "devices": [{"id": 3}, {"id": 4, "is_non_pc": True}, {"id": 6, "hidden_from_overview": True}]},
        {"classroom": {"id": 3, "router_id": 1, "is_service": True}, "devices": [{"id": 5}]},
    ]
    monkeypatch.setattr(gateway.classroom_client, "get_json", AsyncMock(return_value={"rooms": entries}))
    wake = AsyncMock(return_value={"sent_count": 1, "failed_count": 0, "results": []})
    shutdown = AsyncMock(return_value={"accepted_count": 1, "failed_count": 0})
    monkeypatch.setattr(gateway, "get_router_connection_from_inventory", AsyncMock(return_value={}))
    monkeypatch.setattr(gateway, "get_router_rest_base_url", lambda _: "http://router")
    monkeypatch.setattr(gateway, "send_wol_packets", wake)
    monkeypatch.setattr(veyon_routes, "dispatch_classroom_action", shutdown)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway.app), base_url="http://test") as client:
        response = await client.post("/api/devices/overview/power", json={"action": action, "device_ids": [1, 1, 2, 3, 4, 5, 6, 99]})
        assert response.status_code == 200
        assert response.json()["accepted_count"] == 2
        assert response.json()["skipped_count"] == 5
        if action == "wake":
            assert [call.args[-1] for call in wake.await_args_list] == [[{"id": 1}], [{"id": 3}]]
            shutdown.assert_not_awaited()
        else:
            assert [call.args[0]["devices"] for call in shutdown.await_args_list] == [[{"id": 1}], [{"id": 3}]]
            assert shutdown.await_args_list[0].kwargs["semaphore"] is shutdown.await_args_list[1].kwargs["semaphore"]
            wake.assert_not_awaited()
            if isinstance(action, dict):
                assert all(isinstance(call.args[2], DeviceAction) and call.args[2].text == "Test message"
                           for call in shutdown.await_args_list)
        forbidden = await client.post("/api/devices/overview/power", json={
            "action": {"action": "command", "text": "placeholder"}, "device_ids": [1],
        })
        assert forbidden.status_code == 403
        invalid = await client.post("/api/devices/overview/power", json={
            "action": {"action": "login", "password": "local-fixture-only"}, "device_ids": [1],
        })
        assert invalid.status_code == 422 and "local-fixture-only" not in invalid.text
