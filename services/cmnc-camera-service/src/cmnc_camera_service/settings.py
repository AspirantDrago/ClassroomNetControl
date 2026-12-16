from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    service_name: str = "cmnc-camera-service"
    host: str = "0.0.0.0"
    port: int = 8005

    viewer_idle_timeout_seconds: int = Field(default=90, ge=15)
    stream_idle_timeout_seconds: float = Field(default=10.0, ge=0)
    stream_stall_timeout_seconds: float = Field(default=30.0, ge=10)
    stream_start_timeout_seconds: float = Field(default=15.0, ge=1, le=30)
    ffmpeg_threads: int = Field(default=2, ge=1, le=16)
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    stream_mode: Literal["auto", "ffmpeg"] = "auto"
    probe_timeout_seconds: float = Field(default=5, ge=1, le=8)
    rtsp_transport: str = "tcp"
    rtsp_timeout_seconds: float = Field(default=10.0, ge=1)
    rtsp_reconnect_delay_seconds: float = Field(default=0.5, ge=0.1, le=10)
    stop_timeout_seconds: float = Field(default=5.0, ge=1)

    relay_api_url: str = "http://127.0.0.1:9997"
    relay_webrtc_url: str = "http://127.0.0.1:8889"
    relay_rtsp_url: str = "rtsp://127.0.0.1:8554"

    # H.264 is the compatible default. Copy is appropriate for browser-compatible sources.
    # Accept legacy HLS values during migration, mapping HEVC to H.264 and AAC to Opus.
    video_mode: Literal["", "h264", "copy", "hevc"] = "h264"
    audio_mode: Literal["opus", "aac", "copy", "none"] = "opus"
    transcode_fps: int = Field(default=25, ge=1, le=60)
    transcode_crf: int = Field(default=20, ge=16, le=35)
    transcode_max_width: int = Field(default=0, ge=0)
    transcode_preset: str = "veryfast"
    transcode_profile: str = "baseline"
    transcode_level: str = "5.1"
    audio_bitrate: str = "96k"

    model_config = SettingsConfigDict(env_prefix="CMNC_CAMERA_", env_file=".env", extra="ignore")


settings = Settings()
