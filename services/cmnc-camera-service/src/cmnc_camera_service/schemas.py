from cmnc_contracts.camera_streams import CAMERA_QUALITY_PATTERN

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    service: str
    status: str


class CameraSessionCreateRequest(BaseModel):
    rtsp_url: str = Field(min_length=1, max_length=4096)
    quality: str = Field(pattern=CAMERA_QUALITY_PATTERN)


class CameraSessionResponse(BaseModel):
    session_id: str
    mode: str
    quality: str
    stream_path: str
    expires_in_seconds: int
    waiting_for_first_segment: bool = False


class CameraSessionStopResponse(BaseModel):
    stopped: bool
    session_id: str
