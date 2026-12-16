import asyncio
import hashlib
import logging
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

from cmnc_camera_service.settings import settings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CameraStream:
    name: str
    ready: asyncio.Event
    task: asyncio.Task[None]
    viewers: int = 0
    idle_since: float = 0


def ffmpeg_command(source: str, target: str) -> list[str]:
    threads = str(settings.ffmpeg_threads)
    args = [
        settings.ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-rtsp_transport", settings.rtsp_transport,
        "-timeout", str(int(settings.rtsp_timeout_seconds * 1_000_000)),
        "-fflags", "+discardcorrupt+genpts", "-threads", threads,
        "-i", source, "-map", "0:v:0",
    ]
    if settings.video_mode == "copy":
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

    if settings.audio_mode != "none":
        args += ["-map", "0:a:0?"]
        if settings.audio_mode == "copy":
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


async def start_process(source: str, target: str) -> asyncio.subprocess.Process:
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *ffmpeg_command(source, target),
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


async def publish(name: str, source: str, ready: asyncio.Event) -> None:
    target = f"{settings.relay_rtsp_url.rstrip('/')}/{name}"
    delay = settings.rtsp_reconnect_delay_seconds
    while True:
        started = monotonic()
        try:
            process = await start_process(source, target)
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

    async def acquire(self, source: str) -> tuple[CameraStream, bool]:
        name = "cmnc_" + hashlib.sha256(source.encode()).hexdigest()[:32]
        async with self.lock:
            stream = self.streams.get(name)
            starting = stream is None
            if stream is None:
                ready = asyncio.Event()
                stream = CameraStream(name, ready, asyncio.create_task(publish(name, source, ready)))
                self.streams[name] = stream
            stream.viewers += 1
        return stream, starting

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
            if names:
                tasks = [self.streams.pop(name).task for name in names]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
