import asyncio
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import httpx
import pytest

from cmnc_api_gateway import main, onvif
from cmnc_contracts.camera_streams import camera_streams


@pytest.mark.parametrize("media, use_capabilities", [(onvif.MEDIA, True), (onvif.MEDIA2, False)])
def test_onvif_discovery_selects_streams_and_keeps_credentials_internal(monkeypatch, media, use_capabilities):
    keyframe_tokens = []

    def respond(request):
        assert request.url.host == "camera.local"
        assert request.url.port == 8088
        root = ET.fromstring(request.content)
        operation = root.find(f"{{{onvif.SOAP}}}Body")[0]
        assert onvif.value(root, "Username") == "user"
        assert "test@pass" not in request.content.decode()
        action = operation.tag.split("}")[-1]
        if action == "GetServices":
            if use_capabilities:
                return httpx.Response(500)
            xml = f"<Service><Namespace>{media}</Namespace><XAddr>http://reported.invalid/onvif/media</XAddr></Service>"
        elif action == "GetCapabilities":
            xml = "<Media><XAddr>http://reported.invalid/onvif/media</XAddr></Media>"
        elif action == "GetProfiles":
            assert request.url.path == "/onvif/media"
            xml = "".join(
                f'<Profiles token="{token}"><Resolution><Width>{width}</Width><Height>{height}</Height></Resolution></Profiles>'
                for token, width, height in [("low", 640, 360), ("mid", 1280, 720), ("high", 1920, 1080), ("clone", 1280, 720)]
            )
        elif action == "SetSynchronizationPoint":
            assert request.url.path == "/onvif/media"
            assert operation.tag == f"{{{media}}}SetSynchronizationPoint"
            keyframe_tokens.append(onvif.value(operation, "ProfileToken"))
            xml = ""
        else:
            assert action == "GetStreamUri"
            assert onvif.value(operation, "Protocol") == "RTSP"
            token = onvif.value(operation, "ProfileToken")
            xml = f"<Uri>rtsp://reported.invalid:554/{'mid' if token == 'clone' else token}</Uri>"
        return httpx.Response(200, text=f"<Response>{xml}</Response>")

    client = httpx.AsyncClient
    monkeypatch.setattr(onvif.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    payload = {"name": "Camera", "onvif": {"host": "camera.local", "port": 8088, "username": "user", "password": "test@pass"}}
    result = asyncio.run(onvif.prepare_camera_payload(payload))
    assert result["rtsp_main_stream"] == "rtsp://user:test%40pass@camera.local:554/high"
    assert result["rtsp_sub_stream"] == "rtsp://user:test%40pass@camera.local:554/low"
    assert result["default_quality"] == "sub"
    assert result["onvif"]["profiles"]["main"]["resolution"] == "1920×1080"
    assert result["onvif"]["profiles"]["sub"]["resolution"] == "640×360"
    public = onvif.public_camera(result)
    assert public["rtsp_main_stream"] is None and public["rtsp_sub_stream"] is None
    mid = next(key for key in public["qualities"] if key.startswith("mid_"))
    assert public["qualities"] == ["main", mid, "sub"]
    assert public["quality_resolutions"][mid] == "1280×720"
    assert "test%40pass" not in repr(public)
    assert "/mid" not in repr(public)
    assert main.get_requested_camera_quality({"quality": mid}, result) == mid
    assert camera_streams(result["rtsp_main_stream"], result["rtsp_sub_stream"], result["onvif"])[mid].endswith("/mid")
    assert public["onvif"] == {"host": "camera.local", "port": 8088, "username": "user"}
    edit = {"name": "Renamed", "onvif": {**public["onvif"], "password": ""}}
    assert asyncio.run(onvif.prepare_camera_payload(edit, result)) == {"name": "Renamed", "onvif": result["onvif"]}

    older_camera = {**result, "onvif": public["onvif"], "default_quality": "main"}
    assert asyncio.run(onvif.discover_camera_resolutions(older_camera)) == {
        "main": "1920×1080",
        "sub": "640×360",
    }
    refreshed = asyncio.run(onvif.prepare_camera_payload({**edit, "default_quality": mid}, older_camera))
    assert refreshed["onvif"] == result["onvif"]
    assert refreshed["default_quality"] == mid
    assert main.get_requested_camera_quality({}, refreshed) == mid
    assert main.get_camera_info(refreshed)["qualities"] == ["main", mid, "sub"]

    asyncio.run(onvif.request_keyframe(result["onvif"], "sub", result["rtsp_sub_stream"]))
    asyncio.run(onvif.request_keyframe(public["onvif"], "main", result["rtsp_main_stream"]))
    asyncio.run(onvif.request_keyframe(result["onvif"], mid, result["onvif"]["profiles"][mid]["rtsp_url"]))
    assert keyframe_tokens == ["low", "high", "mid"]


@pytest.mark.asyncio
async def test_refresh_profiles_uses_saved_connection_and_only_writes_changes(monkeypatch):
    camera = {
        "is_enabled": True, "updated_at": "2026-12-30T12:00:00Z", "default_quality": "sub",
        "onvif": {"host": "camera.local", "port": 80, "username": "user", "profiles_complete": True},
        "rtsp_main_stream": "rtsp://user:test%40pass@camera.local/high",
        "rtsp_sub_stream": "rtsp://user:test%40pass@camera.local/low",
    }
    monkeypatch.setattr(main, "get_current_principal", AsyncMock())
    monkeypatch.setattr(main, "ensure_classroom_access", AsyncMock())
    monkeypatch.setattr(main, "get_camera_or_404", AsyncMock(return_value=camera))
    save = AsyncMock(side_effect=lambda path, json: {**camera, **json})
    monkeypatch.setattr(main.classroom_client, "patch_json", save)
    stream = onvif.MediaStream(camera["rtsp_main_stream"], onvif.MEDIA, "/media", "high", "2560×1440")
    discover = AsyncMock(return_value={"main": stream})
    monkeypatch.setattr(onvif, "discover", discover)

    first, second = await asyncio.gather(
        main.refresh_camera_profiles(1, 42, None, None),
        main.refresh_camera_profiles(1, 42, None, None),
    )
    discover.assert_awaited_once()
    assert first == second == {
        "qualities": ["main"], "quality_resolutions": {"main": "2560×1440"}, "default_quality": "main",
    }
    assert discover.call_args.args[0].password.get_secret_value() == "test@pass"
    saved = save.call_args.kwargs["json"]
    assert saved["expected_updated_at"] == camera["updated_at"]
    assert saved["rtsp_sub_stream"] is None
    assert saved["default_quality"] == "main"
    assert saved["onvif"]["profiles"]["main"]["resolution"] == "2560×1440"
    camera.update(saved)
    assert await main.refresh_camera_profiles(1, 42, None, None) == first
    save.assert_awaited_once()

    discover.side_effect = TimeoutError()
    with pytest.raises(main.HTTPException) as error:
        await main.refresh_camera_profiles(1, 42, None, None)
    assert error.value.status_code == 422
    save.assert_awaited_once()
    assert (1, 42) not in main._refreshing_cameras
