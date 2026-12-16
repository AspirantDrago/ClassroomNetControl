from cmnc_contracts.camera_streams import CAMERA_QUALITY_PATTERN

from pydantic import BaseModel, Field


class CameraSource(BaseModel):
    rtsp_url: str = Field(min_length=1, max_length=4096)
    quality: str = Field(pattern=CAMERA_QUALITY_PATTERN)


class CameraSessionCreateRequest(CameraSource):
    owner: str = Field(min_length=1, max_length=128)


class CameraSessionResponse(BaseModel):
    session_id: str
    quality: str
    expires_in_seconds: int
    starting: bool


class CameraSessionAccess(BaseModel):
    owner: str = Field(min_length=1, max_length=128)


class CameraOffer(CameraSessionAccess):
    sdp: str = Field(min_length=1, max_length=65536)
