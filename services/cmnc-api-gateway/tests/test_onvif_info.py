import asyncio
import json
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import httpx
import pytest

from cmnc_api_gateway import main, onvif, onvif_info
from cmnc_api_gateway.schemas import PrincipalResponse


CAMERA = {
    "id": 5,
    "is_enabled": True,
    "onvif": {"host": "camera.local", "port": 80, "username": "viewer"},
    "rtsp_main_stream": "rtsp://viewer:local-password@camera.local:554/main",
}


def test_camera_information_returns_partial_data_and_redacts_secrets(monkeypatch):
    def respond(request):
        assert request.url.host == "camera.local"
        operation = ET.fromstring(request.content).find(f"{{{onvif.SOAP}}}Body")[0]
        action = onvif_info.local_name(operation.tag)
        if action == "GetServices":
            xml = f"<Service><Namespace>{onvif.MEDIA2}</Namespace><XAddr>http://advertised.local/media2</XAddr></Service>"
        elif action == "GetDeviceInformation":
            xml = "<Model>Cam X</Model><Password>field-password</Password>"
        elif action == "GetProfiles":
            assert request.url.path == "/media2"
            xml = '<Profiles token="high"><Name>High</Name></Profiles><Profiles token="low"><Name>Low</Name></Profiles>'
        elif action == "GetStreamUri":
            token = onvif.value(operation, "ProfileToken")
            xml = f"<Uri>rtsp://viewer:local-password@camera.local/{token}?token=query-secret</Uri>"
        else:
            return httpx.Response(400)
        return httpx.Response(200, text=f"<Response><{action}Response>{xml}</{action}Response></Response>")

    monkeypatch.setattr(onvif_info, "camera_client", lambda _: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    report = asyncio.run(onvif_info.collect_camera_info(CAMERA))
    assert report["unavailable_requests"] > 0
    device = next(section for section in report["sections"] if section["name"] == "Устройство")
    identity = next(entry for entry in device["entries"] if entry["operation"] == "GetDeviceInformation")
    assert identity["data"] == {"GetDeviceInformationResponse": {"Model": "Cam X"}}
    payload = json.dumps(report)
    assert "rtsp://camera.local/high" in payload and "rtsp://camera.local/low" in payload
    assert "field-password" not in payload and "local-password" not in payload and "query-secret" not in payload


@pytest.mark.parametrize(("role", "principal_type", "status"), [
    ("superadmin", "user", 200), ("admin", "user", 200),
    ("moderator", "user", 403), ("teacher", "user", 403),
    ("admin", "workstation", 403),
])
def test_camera_information_requires_an_administrator(monkeypatch, role, principal_type, status):
    async def run():
        principal = PrincipalResponse(
            principal_type=principal_type, id=1, role=role, display_name="Test", classroom_ids=[1],
            permissions=["classrooms:manage"],
        )
        monkeypatch.setattr(main, "get_current_principal", AsyncMock(return_value=principal))
        check_access = AsyncMock()
        monkeypatch.setattr(main, "ensure_classroom_access", check_access)
        monkeypatch.setattr(main, "get_camera_or_404", AsyncMock(return_value=CAMERA))
        collect = AsyncMock(return_value={"sections": []})
        monkeypatch.setattr(main, "collect_camera_info", collect)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.get("/api/classrooms/1/cameras/5/info")
        assert response.status_code == status
        if status == 200:
            check_access.assert_awaited_once_with(principal, 1)
            collect.assert_awaited_once_with(CAMERA)
            assert response.headers["Cache-Control"] == "no-store"
        else:
            check_access.assert_not_awaited()
            collect.assert_not_awaited()

    asyncio.run(run())
