import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request

from cmnc_camera_service.probe import inspect_source
from cmnc_camera_service.schemas import (
    CameraOffer,
    CameraSessionAccess,
    CameraSessionCreateRequest,
    CameraSessionResponse,
    CameraSource,
)
from cmnc_camera_service.session_store import CameraSession, CameraSessionStore
from cmnc_camera_service.settings import settings
from cmnc_camera_service.stream import CameraStreams

logger = logging.getLogger(__name__)
sessions = CameraSessionStore(settings.viewer_idle_timeout_seconds)
streams = CameraStreams()


class HealthCheckAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5 and args[1:3] == ("GET", "/health"))


logging.getLogger("uvicorn.access").addFilter(HealthCheckAccessFilter())


def source_url(payload: CameraSource) -> str:
    url = payload.rtsp_url.strip()
    if not url.startswith(("rtsp://", "rtsps://")):
        raise HTTPException(422, "Укажите корректный адрес RTSP.")
    return url


async def wait_for_stream(name: str) -> None:
    try:
        async with asyncio.timeout(settings.stream_start_timeout_seconds):
            await streams.streams[name].ready.wait()
    except TimeoutError:
        raise HTTPException(504, "Камера не начала передавать видео вовремя.") from None


async def close_session(client: httpx.AsyncClient, session: CameraSession) -> None:
    if not sessions.remove(session):
        return
    streams.release(session.stream_key)
    async with session.offer_lock:
        if session.relay_location:
            try:
                response = await client.delete(f"{settings.relay_webrtc_url}{session.relay_location}", timeout=3)
                if response.status_code != 404:
                    response.raise_for_status()
            except httpx.HTTPError:
                logger.warning("Could not close the WebRTC peer for %s", session.stream_key)


async def cleanup(client: httpx.AsyncClient) -> None:
    while True:
        await asyncio.sleep(2)
        await asyncio.gather(*(close_session(client, session) for session in sessions.expired()))
        await streams.collect()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with httpx.AsyncClient(trust_env=False) as client:
        app.state.relay_client = client
        streams.relay = client
        cleanup_task = asyncio.create_task(cleanup(client))
        try:
            yield
        finally:
            cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup_task
            await asyncio.gather(*(close_session(client, session) for session in list(sessions.sessions.values())))
            await streams.collect(shutdown=True)
            streams.relay = None


app = FastAPI(title=settings.service_name, lifespan=lifespan, telemetry={"logs": False})


@app.get("/health")
async def health(request: Request) -> dict[str, str]:
    try:
        response = await request.app.state.relay_client.get(f"{settings.relay_api_url}/v3/info", timeout=2)
        response.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(503, "WebRTC relay is unavailable") from None
    return {"service": settings.service_name, "status": "ok"}


@app.post("/internal/camera/test")
async def test_source(payload: CameraSource) -> dict[str, bool]:
    stream, _ = await streams.acquire(source_url(payload))
    try:
        await wait_for_stream(stream.name)
        if stream.direct_source and await inspect_source(
            f"{settings.relay_rtsp_url.rstrip('/')}/{stream.playback_name}", transport="tcp",
        ) is None:
            raise HTTPException(504, "Камера не начала передавать видео вовремя.")
        return {"ready": True}
    finally:
        streams.release(stream.name)


@app.post("/internal/camera/sessions", response_model=CameraSessionResponse, status_code=201)
async def create_camera_session(payload: CameraSessionCreateRequest) -> CameraSessionResponse:
    stream, starting = await streams.acquire(source_url(payload))
    session = sessions.create(payload.owner, stream.name)
    return CameraSessionResponse(
        session_id=session.id,
        quality=payload.quality,
        expires_in_seconds=sessions.idle_timeout_seconds,
        starting=starting,
    )


def require_session(session_id: str, owner: str) -> CameraSession:
    session = sessions.get(session_id, owner)
    if not session:
        raise HTTPException(404, "Сессия камеры завершена.")
    return session


@app.post("/internal/camera/sessions/{session_id}/offer")
async def offer(session_id: str, payload: CameraOffer, request: Request) -> dict[str, str]:
    session = require_session(session_id, payload.owner)
    client = request.app.state.relay_client
    async with session.offer_lock:
        require_session(session_id, payload.owner)
        if session.relay_location:
            raise HTTPException(409, "WebRTC-соединение уже создано.")
        sessions.touch(session, minimum_seconds=settings.stream_start_timeout_seconds + 15)
        await wait_for_stream(session.stream_key)
        require_session(session_id, payload.owner)

        stream = streams.streams[session.stream_key]
        path = f"/{stream.playback_name}/whep"
        timeout = (min(settings.stream_start_timeout_seconds, 12) + 2) if stream.direct_source else 8
        try:
            async def negotiate() -> httpx.Response:
                return await client.post(
                    f"{settings.relay_webrtc_url}{path}",
                    content=payload.sdp.encode("utf-8"),
                    headers={"Content-Type": "application/sdp"},
                    timeout=timeout,
                )

            response = await negotiate()
            if response.status_code in {400, 404} and stream.direct_source:
                config = await client.get(
                    f"{settings.relay_api_url}/v3/config/paths/get/{stream.playback_name}", timeout=3,
                )
                if config.status_code == 404:
                    await streams.register_direct(stream)
                    # The next request can use the restored on-demand path.
            response.raise_for_status()
        except httpx.HTTPError:
            raise HTTPException(502, "Не удалось согласовать WebRTC-поток камеры.") from None
        location = response.headers.get("Location", "")
        if response.status_code != 201 or not re.fullmatch(rf"{path}/[0-9a-f-]+", location):
            raise HTTPException(502, "Сервер WebRTC не вернул корректный ответ.")
        session.relay_location = location
        require_session(session_id, payload.owner)
        sessions.touch(session)
        return {"sdp": response.text}


@app.post("/internal/camera/sessions/{session_id}/heartbeat")
async def heartbeat(session_id: str, payload: CameraSessionAccess) -> dict[str, bool]:
    session = require_session(session_id, payload.owner)
    sessions.touch(session)
    return {"active": True}


@app.post("/internal/camera/sessions/{session_id}/stop")
async def stop(session_id: str, payload: CameraSessionAccess, request: Request) -> dict[str, bool]:
    session = sessions.get(session_id, payload.owner)
    if session:
        await close_session(request.app.state.relay_client, session)
    return {"stopped": session is not None}


def run() -> None:
    uvicorn.run("cmnc_camera_service.main:app", host=settings.host, port=settings.port)
