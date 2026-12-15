import asyncio
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import httpx
import pytest

from cmnc_api_gateway import main, onvif, onvif_control
from cmnc_api_gateway.schemas import PrincipalResponse


CAMERA = {
    "id": 15,
    "is_enabled": True,
    "onvif": {"host": "camera.local", "profiles": {"main": {"namespace": onvif.MEDIA2, "token": "p1"}}},
    "rtsp_main_stream": "rtsp://operator:password@camera.local:554/main",
}


def test_onvif_controls_discover_and_send_supported_commands(monkeypatch):
    commands = []

    def respond(request):
        assert request.url.host == "camera.local"
        operation = ET.fromstring(request.content).find(f"{{{onvif.SOAP}}}Body")[0]
        action = operation.tag.rsplit("}", 1)[-1]
        if action == "GetServices":
            xml = "".join(f"<Service><Namespace>{ns}</Namespace><XAddr>http://advertised.local/{path}</XAddr></Service>"
                          for ns, path in [(onvif.MEDIA2, "media"), (onvif_control.PTZ, "ptz")])
        elif action == "GetServiceCapabilities":
            xml = '<Capabilities AuxiliaryCommands="tt:IRLamp|On tt:IRLamp|Off"/>'
        elif action == "GetProfiles":
            xml = '<Profiles token="p1"><Configurations><PTZ token="config"><NodeToken>n1</NodeToken></PTZ></Configurations></Profiles>'
        elif action == "GetNode":
            xml = "<PTZNode><HomeSupported>true</HomeSupported><RelativePanTiltTranslationSpace/><ContinuousZoomVelocitySpace/></PTZNode>"
        else:
            commands.append((action, operation))
            xml = ""
        return httpx.Response(200, text=f"<Response>{xml}</Response>")

    monkeypatch.setattr(onvif_control, "camera_client", lambda _: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    onvif_control.targets.clear()

    async def run():
        assert await onvif_control.camera_control(CAMERA, "main") == {
            "pan_tilt": True, "zoom": True, "home": True, "save_home": True, "light": True, "light_on": None,
        }
        for action in ("up", "left", "zoom_in", "home", "save_home"):
            await onvif_control.camera_control(CAMERA, "main", action)
        assert (await onvif_control.camera_control(CAMERA, "main", "light", True))["light_on"] is True

    asyncio.run(run())
    assert [action for action, _ in commands] == [
        "RelativeMove", "RelativeMove", "ContinuousMove", "GotoHomePosition", "SetHomePosition", "SendAuxiliaryCommand",
    ]
    assert next(onvif.elements(commands[0][1], "PanTilt")).attrib == {"x": "0.0", "y": "0.08"}
    assert next(onvif.elements(commands[1][1], "PanTilt")).attrib == {"x": "-0.08", "y": "0.0"}
    assert onvif.value(commands[2][1], "Timeout") == "PT1S"
    assert onvif.value(commands[5][1], "AuxiliaryCommand") == "tt:IRLamp|On"


def test_unsupported_control_does_not_send_an_onvif_command():
    request = AsyncMock()
    with pytest.raises(onvif_control.UnsupportedControl):
        asyncio.run(onvif_control.operate(request, onvif_control.ControlTarget(), "up", None))
    request.assert_not_awaited()


@pytest.mark.parametrize(("principal_type", "role", "action", "status", "can_save_home"), [
    ("user", "teacher", "up", 200, False),
    ("user", "teacher", "home", 200, False),
    ("user", "teacher", "save_home", 403, False),
    ("user", "moderator", "save_home", 403, False),
    ("user", "admin", "save_home", 200, True),
    ("user", "superadmin", "save_home", 200, True),
    ("workstation", "workstation", "up", 403, False),
])
def test_camera_control_permissions(monkeypatch, principal_type, role, action, status, can_save_home):
    async def run():
        principal = PrincipalResponse(
            principal_type=principal_type, id=1, role=role, display_name="Test", classroom_ids=[1], permissions=[],
        )
        monkeypatch.setattr(main, "get_current_principal", AsyncMock(return_value=principal))
        access = AsyncMock()
        monkeypatch.setattr(main, "ensure_classroom_access", access)
        monkeypatch.setattr(main, "get_camera_or_404", AsyncMock(return_value=CAMERA))
        send = AsyncMock(return_value={"pan_tilt": True, "home": True, "save_home": True})
        monkeypatch.setattr(main, "camera_control", send)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.post("/api/classrooms/1/cameras/15/control", json={"quality": "main", "action": action})
        assert response.status_code == status
        if status == 200:
            access.assert_awaited_once_with(principal, 1)
            send.assert_awaited_once_with(CAMERA, "main", action, None)
            assert response.json() == {"pan_tilt": True, "home": True, "save_home": can_save_home}
        else:
            access.assert_not_awaited()
            send.assert_not_awaited()
    asyncio.run(run())
