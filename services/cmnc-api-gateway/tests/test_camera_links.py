import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from cmnc_api_gateway import main
from cmnc_api_gateway.schemas import PrincipalResponse


@pytest.mark.parametrize("role,principal_type,status", [
    ("admin", "user", 200), ("superadmin", "user", 200),
    ("teacher", "user", 403), ("admin", "workstation", 403),
])
def test_camera_links_require_administrator_and_use_selected_stream(monkeypatch, role, principal_type, status):
    async def run():
        principal = PrincipalResponse(
            principal_type=principal_type, id=1, role=role, display_name="Test", classroom_ids=[1], permissions=[],
        )
        monkeypatch.setattr(main, "get_current_principal", AsyncMock(return_value=principal))
        access = AsyncMock()
        monkeypatch.setattr(main, "ensure_classroom_access", access)
        camera = {
            "id": 5, "is_enabled": True, "rtsp_main_stream": "rtsp://camera.local/main",
            "onvif": {"host": "2001:db8::1", "port": 8080, "profiles": {
                "mid_0123456789ab": {"rtsp_url": "rtsp://operator:escaped%40password@[2001:db8::1]/middle"},
            }},
        }
        monkeypatch.setattr(main, "get_camera_or_404", AsyncMock(return_value=camera))
        rtsp = camera["onvif"]["profiles"]["mid_0123456789ab"]["rtsp_url"]
        source = AsyncMock(return_value={"rtsp_url": rtsp})
        monkeypatch.setattr(main, "get_camera_source", source)
        path = "/api/classrooms/1/cameras/5/link?quality=mid_0123456789ab"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.get(f"{path}&kind=rtsp")
            web = await client.get(f"{path}&kind=web")
        assert response.status_code == web.status_code == status
        if status == 200:
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json() == {"url": rtsp}
            assert web.json() == {"url": "http://[2001:db8::1]:8080/"}
            source.assert_awaited_once_with(1, 5, "mid_0123456789ab")
            assert access.await_count == 2
        else:
            access.assert_not_awaited()
            source.assert_not_awaited()

    asyncio.run(run())


def test_rtsp_web_address_has_no_rtsp_credentials_or_port():
    url = "rtsp://operator:escaped%40password@camera.example:8554/live"
    assert main.get_camera_web_url({}, url) == "http://camera.example/"
