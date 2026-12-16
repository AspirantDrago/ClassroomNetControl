import asyncio
import json
from dataclasses import dataclass

from cmnc_camera_service.settings import settings


@dataclass(frozen=True, slots=True)
class StreamEncoding:
    video: str
    audio: str
    direct: bool = False


def choose_encoding(tracks: list[dict]) -> StreamEncoding:
    video_tracks = [track for track in tracks if track.get("codec_type") == "video"]
    audio_tracks = [track for track in tracks if track.get("codec_type") == "audio"]
    video = video_tracks[0] if video_tracks else {}
    audio = audio_tracks[0] if audio_tracks else {}
    width = video.get("width", 0)
    video_ok = (
        video.get("codec_name") == "h264"
        and video.get("has_b_frames") == 0
        and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
        and video.get("profile") in {"Baseline", "Constrained Baseline", "Main", "High", "Constrained High"}
        and isinstance(width, int)
        and (settings.transcode_max_width == 0 or 0 < width <= settings.transcode_max_width)
    )
    audio_ok = audio.get("codec_name") in {"opus", "pcm_alaw", "pcm_mulaw", "g722"}
    omit_audio = settings.audio_mode == "none"
    return StreamEncoding(
        video="copy" if video_ok else "h264",
        audio="none" if omit_audio else ("copy" if not audio_tracks or audio_ok else "opus"),
        direct=video_ok and len(video_tracks) == 1 and len(audio_tracks) <= 1
        and (not audio_tracks or (audio_ok and not omit_audio)),
    )


async def inspect_source(source: str, *, transport: str | None = None) -> StreamEncoding | None:
    try:
        process = await asyncio.create_subprocess_exec(
            settings.ffprobe_path, "-v", "error", "-rtsp_transport", transport or settings.rtsp_transport,
            "-timeout", str(int(settings.probe_timeout_seconds * 1_000_000)),
            "-analyzeduration", "1500000", "-show_entries",
            "stream=codec_type,codec_name,profile,pix_fmt,has_b_frames,width",
            "-of", "json", source,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None

    try:
        async with asyncio.timeout(settings.probe_timeout_seconds):
            output, _ = await process.communicate()
    except TimeoutError:
        return None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.communicate()

    if process.returncode:
        return None
    try:
        return choose_encoding(json.loads(output)["streams"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
