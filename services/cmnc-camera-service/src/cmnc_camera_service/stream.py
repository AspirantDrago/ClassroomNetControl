import asyncio
import hashlib
import logging
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

import httpx

from cmnc_camera_service.probe import StreamEncoding, inspect_source
from cmnc_camera_service.settings import settings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CameraStream:
    name: str
    ready: asyncio.Event
    task: asyncio.Task[None] | None = None
    direct_source: str | None = None
    viewers: int = 0
    idle_since: float = 0

    @property
    def playback_name(self) -> str:
        # Keep partially registered or orphaned pull paths away from FFmpeg publishers.
        return f"{self.name}de" if self.direct_source else self.name


def fallback_encoding() -> StreamEncoding:
    return StreamEncoding(
        video="copy" if settings.video_mode == "copy" else "h264",
        audio=settings.audio_mode,
    )


def ffmpeg_command(source: str, target: str, encoding: StreamEncoding) -> list[str]:
    threads = str(settings.ffmpeg_threads)
    args = [
        settings.ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-rtsp_transport", settings.rtsp_transport,
        "-timeout", str(int(settings.rtsp_timeout_seconds * 1_000_000)),
        "-fflags", "+discardcorrupt+genpts", "-threads", threads,
        "-i", source, "-map", "0:v:0",
    ]
    if encoding.video == "copy":
        args += ["-c:v", "copy"]
    else:
        fps = str(settings.transcode_fps)
        filters = [f"fps={fps}"]
        if settings.transcode_max_width:
            filters.append(f"scale='min({settings.transcode_max_width},iw)':-2")
        args += [
            "-vf", ",".join(filters), "-filter_threads", "1",
            "-c:v", "libx264", "-threads:v", threads, "-pix_fmt", "yuv420p",
            "-preset", settings.transcode_preset, "-tune", "zerolatency",
            "-profile:v", settings.transcode_profile, "-level:v", settings.transcode_level,
            "-crf", str(settings.transcode_crf), "-g", fps, "-bf", "0", "-sc_threshold", "0",
        ]

    if encoding.audio != "none":
        args += ["-map", "0:a:0?"]
        if encoding.audio == "copy":
            args += ["-c:a", "copy"]
        else:
            args += ["-c:a", "libopus", "-ac", "2", "-ar", "48000", "-b:a", settings.audio_bitrate]

    return args + ["-f", "rtsp", "-rtsp_transport", "tcp", "-muxdelay", "0", target]


async def stop_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), settings.stop_timeout_seconds)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def wait_for_progress(process: asyncio.subprocess.Process, ready: asyncio.Event) -> None:
    assert process.stdout is not None
    last_frame = 0
    deadline = monotonic() + settings.stream_stall_timeout_seconds
    while True:
        async with asyncio.timeout(max(0, deadline - monotonic())):
            line = await process.stdout.readline()
        if not line:
            await process.wait()
            return
        if line.startswith(b"frame="):
            frame = int(line.partition(b"=")[2])
            if frame > last_frame:
                last_frame = frame
                ready.set()
                deadline = monotonic() + settings.stream_stall_timeout_seconds


async def start_process(source: str, target: str, encoding: StreamEncoding) -> asyncio.subprocess.Process:
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *ffmpeg_command(source, target, encoding),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    ))
    try:
        return await asyncio.shield(spawn)
    except asyncio.CancelledError:
        with suppress(OSError):
            await stop_process(await spawn)
        raise


async def publish(name: str, source: str, ready: asyncio.Event, encoding: StreamEncoding) -> None:
    target = f"{settings.relay_rtsp_url.rstrip('/')}/{name}"
    delay = settings.rtsp_reconnect_delay_seconds
    while True:
        started = monotonic()
        try:
            process = await start_process(source, target, encoding)
            try:
                await wait_for_progress(process, ready)
                logger.warning("Camera publisher %s disconnected (exit %s)", name, process.returncode)
            finally:
                ready.clear()
                await stop_process(process)
        except TimeoutError:
            logger.warning("Camera publisher %s stopped producing video", name)
        except OSError:
            logger.warning("Could not start camera publisher %s", name)

        if monotonic() - started > settings.stream_stall_timeout_seconds:
            delay = settings.rtsp_reconnect_delay_seconds
        await asyncio.sleep(delay)
        delay = min(delay * 2, 10.0)


class CameraStreams:
    def __init__(self) -> None:
        self.streams: dict[str, CameraStream] = {}
        self.lock = asyncio.Lock()
        self.relay: httpx.AsyncClient | None = None
        self.encodings: OrderedDict[str, tuple[float, StreamEncoding]] = OrderedDict()

    async def acquire(self, source: str) -> tuple[CameraStream, bool]:
        name = "cmnc_" + hashlib.sha256(source.encode()).hexdigest()[:32]
        async with self.lock:
            stream = self.streams.get(name)
            starting = stream is None
            if stream is None:
                stream = CameraStream(name, asyncio.Event())
                self.streams[name] = stream
                stream.task = asyncio.create_task(self.prepare(stream, source))
            stream.viewers += 1
        return stream, starting

    async def prepare(self, stream: CameraStream, source: str) -> None:
        encoding = fallback_encoding()
        if settings.stream_mode == "auto":
            encoding = StreamEncoding("h264", "none" if settings.audio_mode == "none" else "opus")
            cached = self.encodings.get(stream.name)
            if cached and cached[0] > monotonic():
                measured = cached[1]
                self.encodings.move_to_end(stream.name)
            else:
                measured = await inspect_source(source)
                if measured:
                    self.encodings[stream.name] = (monotonic() + 300, measured)
                    self.encodings.move_to_end(stream.name)
                    if len(self.encodings) > 256:
                        self.encodings.popitem(last=False)
            if measured:
                encoding = measured
                if measured.direct and self.relay is not None and settings.rtsp_transport in {"tcp", "udp"}:
                    stream.direct_source = source
                    try:
                        await self.register_direct(stream)
                    except httpx.HTTPError:
                        stream.direct_source = None
                        logger.warning("Direct RTSP registration failed for %s; using FFmpeg", stream.name)
                    else:
                        logger.info("Camera stream %s uses direct RTSP", stream.name)
                        stream.ready.set()
                        return

        logger.info("Camera stream %s uses FFmpeg (video=%s, audio=%s)", stream.name, encoding.video, encoding.audio)
        await publish(stream.name, source, stream.ready, encoding)

    async def register_direct(self, stream: CameraStream) -> None:
        assert self.relay is not None and stream.direct_source is not None
        base = f"{settings.relay_api_url}/v3/config/paths"
        payload = {
            "source": stream.direct_source,
            "sourceOnDemand": True,
            "sourceOnDemandStartTimeout": f"{max(1, min(settings.stream_start_timeout_seconds, 12)):g}s",
            "sourceOnDemandCloseAfter": f"{max(0.1, settings.stream_idle_timeout_seconds):g}s",
            "rtspTransport": settings.rtsp_transport,
        }
        response = await self.relay.post(f"{base}/add/{stream.playback_name}", json=payload, timeout=3)
        if response.status_code in {400, 409}:
            response = await self.relay.post(f"{base}/replace/{stream.playback_name}", json=payload, timeout=3)
        response.raise_for_status()

    async def dispose(self, stream: CameraStream) -> None:
        if stream.task and not stream.task.done():
            stream.task.cancel()
            await asyncio.gather(stream.task, return_exceptions=True)
        if stream.direct_source and self.relay is not None:
            try:
                response = await self.relay.delete(
                    f"{settings.relay_api_url}/v3/config/paths/delete/{stream.playback_name}", timeout=3,
                )
                if response.status_code != 404:
                    response.raise_for_status()
            except httpx.HTTPError:
                logger.warning("Could not remove direct RTSP path %s", stream.name)

    def release(self, name: str) -> None:
        stream = self.streams[name]
        stream.viewers -= 1
        if stream.viewers == 0:
            stream.idle_since = monotonic()

    async def collect(self, *, shutdown: bool = False) -> None:
        async with self.lock:
            now = monotonic()
            names = [
                name for name, stream in self.streams.items()
                if shutdown or (stream.viewers == 0 and now - stream.idle_since >= settings.stream_idle_timeout_seconds)
            ]
            await asyncio.gather(*(self.dispose(self.streams.pop(name)) for name in names))
