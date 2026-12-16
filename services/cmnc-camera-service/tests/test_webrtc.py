import asyncio
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from cmnc_camera_service import main
from cmnc_camera_service.session_store import CameraSessionStore
from cmnc_camera_service.stream import CameraStreams, ffmpeg_command


class CameraWebRtcTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = CameraSessionStore(90)
        self.streams = CameraStreams()
        self.requests = []
        self.publisher_starts = 0

        async def publisher(name, source, ready):
            self.publisher_starts += 1
            ready.set()
            await asyncio.Future()

        def relay(request):
            self.requests.append((request.method, request.url.path))
            if request.method == "POST" and request.url.path.endswith("/whep"):
                self.assertEqual(request.headers["content-type"], "application/sdp")
                self.assertEqual(request.content, b"v=0\r\n")
                return httpx.Response(
                    201, text="v=0\r\nanswer", headers={"Location": request.url.path + "/1234-abcd"},
                )
            if request.method == "DELETE":
                return httpx.Response(200)
            return httpx.Response(404)

        self.relay = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(relay)))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test",
        ))
        self.enterContext(patch.multiple(main, sessions=self.sessions, streams=self.streams))
        self.enterContext(patch("cmnc_camera_service.stream.publish", publisher))
        self.addAsyncCleanup(self.streams.collect, shutdown=True)
        main.app.state.relay_client = self.relay

    async def create(self, owner):
        response = await self.client.post("/internal/camera/sessions", json={
            "owner": owner, "rtsp_url": "rtsp://fixture/live", "quality": "main",
        })
        self.assertEqual(response.status_code, 201)
        return response.json()["session_id"]

    async def test_offer_authorization_and_shared_publisher_cleanup(self):
        first = await self.create("user:1:1")
        second = await self.create("user:2:1")
        await asyncio.sleep(0)
        self.assertEqual(self.publisher_starts, 1)
        path = f"/internal/camera/sessions/{first}"
        offer = {"owner": "user:2:1", "sdp": "v=0\r\n"}
        self.assertEqual((await self.client.post(f"{path}/offer", json=offer)).status_code, 404)
        self.assertEqual(self.requests, [])
        offer["owner"] = "user:1:1"
        response = await self.client.post(f"{path}/offer", json=offer)
        self.assertEqual(response.json(), {"sdp": "v=0\r\nanswer"})
        self.assertEqual((await self.client.post(f"{path}/offer", json=offer)).status_code, 409)
        self.assertEqual((await self.client.post(f"{path}/stop", json=offer)).json(), {"stopped": True})
        self.assertEqual(self.requests[-1][0], "DELETE")
        [stream] = self.streams.streams.values()
        self.assertEqual(stream.viewers, 1)

        self.sessions.sessions[second].expires_at = monotonic() - 1
        self.assertEqual(
            (await self.client.post(f"/internal/camera/sessions/{second}/heartbeat", json={"owner": "user:2:1"}))
            .status_code, 404,
        )
        for session in self.sessions.expired():
            await main.close_session(self.relay, session)
        self.assertEqual(stream.viewers, 0)
        with patch.object(main.settings, "stream_idle_timeout_seconds", 0):
            await self.streams.collect()
        self.assertEqual(self.streams.streams, {})
        self.assertTrue(stream.task.cancelled())

    def test_ffmpeg_uses_webrtc_compatible_codecs(self):
        with patch.multiple(main.settings, video_mode="h264", audio_mode="aac"):
            command = ffmpeg_command("rtsp://fixture/input", "rtsp://relay/output")
        self.assertEqual(command[command.index("-c:v") + 1], "libx264")
        self.assertEqual(command[command.index("-c:a") + 1], "libopus")
        self.assertEqual(command[-7:-1], ["-f", "rtsp", "-rtsp_transport", "tcp", "-muxdelay", "0"])
        self.assertEqual(command[-1], "rtsp://relay/output")
