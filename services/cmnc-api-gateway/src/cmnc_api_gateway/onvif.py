"""Resolve a camera's ONVIF media profiles into URLs for the existing RTSP player."""

import asyncio
import base64
import hashlib
import ipaddress
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from cmnc_contracts.camera_streams import camera_streams

SOAP = "http://www.w3.org/2003/05/soap-envelope"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
MEDIA2 = "http://www.onvif.org/ver20/media/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
SECURITY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
UTILITY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TOKEN_PROFILE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
MESSAGE_PROFILE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0"
MAX_REPLY = 512 * 1024


class OnvifConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    host: str = Field(max_length=253)
    port: int = Field(default=80, ge=1, le=65535, strict=True)
    username: str = Field(default="", max_length=255)
    password: SecretStr = Field(default=SecretStr(""), max_length=512)

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        value = value.strip().lower()
        bare = value.removeprefix("[").removesuffix("]")
        if "%" not in bare:
            try:
                return str(ipaddress.ip_address(bare))
            except ValueError:
                pass
        if re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.?", value):
            return value
        raise ValueError("Invalid camera host")


class OnvifError(Exception):
    pass


def elements(node: ET.Element, name: str):
    return (item for item in node.iter() if item.tag.rsplit("}", 1)[-1] == name)


def value(node: ET.Element, name: str) -> str:
    item = next(elements(node, name), None)
    return (item.text or "").strip() if item is not None else ""


def authority(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def envelope(operation: ET.Element, settings: OnvifConnection) -> bytes:
    root = ET.Element(f"{{{SOAP}}}Envelope")
    if settings.username:
        header = ET.SubElement(root, f"{{{SOAP}}}Header")
        security = ET.SubElement(header, f"{{{SECURITY}}}Security")
        token = ET.SubElement(security, f"{{{SECURITY}}}UsernameToken")
        nonce = secrets.token_bytes(16)
        created = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        digest = hashlib.sha1(nonce + created.encode() + settings.password.get_secret_value().encode()).digest()
        ET.SubElement(token, f"{{{SECURITY}}}Username").text = settings.username
        ET.SubElement(token, f"{{{SECURITY}}}Password", Type=f"{TOKEN_PROFILE}#PasswordDigest").text = base64.b64encode(digest).decode()
        ET.SubElement(token, f"{{{SECURITY}}}Nonce", EncodingType=f"{MESSAGE_PROFILE}#Base64Binary").text = base64.b64encode(nonce).decode()
        ET.SubElement(token, f"{{{UTILITY}}}Created").text = created
    ET.SubElement(root, f"{{{SOAP}}}Body").append(operation)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@dataclass(frozen=True)
class MediaStream:
    url: str
    namespace: str
    path: str
    token: str
    resolution: str | None

    def profile(self) -> dict[str, str | None]:
        return {
            "namespace": self.namespace,
            "path": self.path,
            "token": self.token,
            "resolution": self.resolution,
        }


ONVIF_ERRORS = (httpx.HTTPError, ET.ParseError, ValueError, OnvifError)


def camera_client(settings: OnvifConnection) -> httpx.AsyncClient:
    auth = httpx.DigestAuth(settings.username, settings.password.get_secret_value()) if settings.username else None
    return httpx.AsyncClient(auth=auth, follow_redirects=False, trust_env=False, timeout=3)


async def call(client, settings, path, ns, action, fields=None):
    operation = ET.Element(f"{{{ns}}}{action}")
    if fields is not None:
        fields(operation)
    body = envelope(operation, settings)
    headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}/{action}"'}
    origin = f"http://{authority(settings.host)}:{settings.port}"
    async with client.stream("POST", origin + path, content=body, headers=headers) as response:
        response.raise_for_status()
        data = bytearray()
        async for part in response.aiter_bytes(chunk_size=16384):
            data.extend(part)
            if len(data) > MAX_REPLY:
                raise OnvifError("ONVIF response exceeds the limit")
    xml = data.decode("utf-8-sig")
    if "\x00" in xml or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise OnvifError("ONVIF response contains an XML declaration of entities")
    result = ET.fromstring(xml)
    if next(elements(result, "Fault"), None) is not None:
        raise OnvifError("Camera returned an ONVIF fault")
    return result


async def discover(settings: OnvifConnection, *, require_complete: bool = False) -> dict[str, MediaStream]:
    device_path = "/onvif/device_service"
    async with camera_client(settings) as client:
        request = partial(call, client, settings)
        services = {}
        try:
            response = await request(device_path, DEVICE, "GetServices",
                lambda node: setattr(ET.SubElement(node, f"{{{DEVICE}}}IncludeCapability"), "text", "false"))
            for service in elements(response, "Service"):
                ns = value(service, "Namespace")
                if ns in (MEDIA, MEDIA2):
                    services[ns] = media_path(value(service, "XAddr"))
        except ONVIF_ERRORS:
            pass
        if not services:
            response = await request(device_path, DEVICE, "GetCapabilities",
                lambda node: setattr(ET.SubElement(node, f"{{{DEVICE}}}Category"), "text", "Media"))
            media = next(elements(response, "Media"), None)
            if media is not None:
                services[MEDIA] = media_path(value(media, "XAddr"))

        for ns in (MEDIA2, MEDIA):
            if ns not in services:
                continue
            path = services[ns]
            try:
                def profile_fields(node):
                    if ns == MEDIA2:
                        ET.SubElement(node, f"{{{ns}}}Type").text = "All"

                response = await request(path, ns, "GetProfiles", profile_fields)
                profiles = sorted(
                    (profile for profile in elements(response, "Profiles") if profile.get("token")),
                    key=profile_rank, reverse=True,
                )
                profiles = [
                    profile for profile in profiles
                    if profile_rank(profile)[0] > 0
                    or any(next(elements(profile, tag), None) is not None
                           for tag in ("VideoEncoder", "VideoEncoderConfiguration", "VideoSource", "VideoSourceConfiguration"))
                    or all(next(elements(profile, tag), None) is None for tag in ("AudioEncoder", "AudioEncoderConfiguration"))
                ]

                async def stream(profile: ET.Element) -> MediaStream | None:
                    def stream_fields(node):
                        if ns == MEDIA2:
                            ET.SubElement(node, f"{{{ns}}}Protocol").text = "RTSP"
                        else:
                            setup = ET.SubElement(node, f"{{{ns}}}StreamSetup")
                            ET.SubElement(setup, f"{{{SCHEMA}}}Stream").text = "RTP-Unicast"
                            transport = ET.SubElement(setup, f"{{{SCHEMA}}}Transport")
                            ET.SubElement(transport, f"{{{SCHEMA}}}Protocol").text = "RTSP"
                        ET.SubElement(node, f"{{{ns}}}ProfileToken").text = profile.get("token")
                    try:
                        result = await request(path, ns, "GetStreamUri", stream_fields)
                        url = rtsp_on_camera(value(result, "Uri"), settings)
                        width, height = profile_dimensions(profile)
                        resolution = f"{width}×{height}" if width and height else None
                        return MediaStream(url, ns, path, profile.attrib["token"], resolution)
                    except ONVIF_ERRORS:
                        return None

                semaphore = asyncio.Semaphore(4)

                async def fetch_stream(profile):
                    async with semaphore:
                        return await stream(profile)

                discovered = await asyncio.gather(*(fetch_stream(profile) for profile in profiles))
                if require_complete and None in discovered:
                    raise OnvifError("Incomplete ONVIF stream response")
                unique = {}
                for item in discovered:
                    if item is not None:
                        unique.setdefault(item.url, item)
                streams = list(unique.values())
                if streams:
                    result = {"main": streams[0]}
                    for item in streams[1:-1]:
                        quality = "mid_" + hashlib.sha256(item.token.encode()).hexdigest()[:12]
                        result[quality] = item
                    if len(streams) > 1:
                        result["sub"] = streams[-1]
                    return result
            except ONVIF_ERRORS:
                continue
    raise OnvifError("Camera has no usable ONVIF video profiles")


def media_path(url: str) -> str:
    parsed = urlsplit(url)
    # Use the configured camera origin, even when XAddr advertises another host.
    if parsed.scheme not in {"http", "https"} or not parsed.path.startswith("/") or parsed.path.startswith("//"):
        raise OnvifError("Invalid ONVIF media endpoint")
    return urlunsplit(("", "", parsed.path, parsed.query, ""))


def profile_dimensions(profile: ET.Element) -> tuple[int, int]:
    resolution = next(elements(profile, "Resolution"), None)
    if resolution is not None:
        try:
            return max(0, int(value(resolution, "Width"))), max(0, int(value(resolution, "Height")))
        except ValueError:
            pass
    return 0, 0


def profile_rank(profile: ET.Element) -> tuple[int, int]:
    width, height = profile_dimensions(profile)
    try:
        bitrate = int(value(profile, "BitrateLimit") or 0)
    except ValueError:
        bitrate = 0
    return width * height, bitrate


def rtsp_on_camera(uri: str, settings: OnvifConnection) -> str:
    parsed = urlsplit(uri)
    if parsed.scheme not in {"rtsp", "rtsps"} or not parsed.hostname:
        raise OnvifError("Invalid RTSP stream URL")
    address = authority(settings.host)
    if parsed.port is not None:
        address += f":{parsed.port}"
    if settings.username:
        user = quote(settings.username, safe="")
        password = quote(settings.password.get_secret_value(), safe="")
        address = f"{user}:{password}@{address}"
    result = urlunsplit((parsed.scheme, address, parsed.path, parsed.query, ""))
    if len(result) > 4096:
        raise OnvifError("RTSP stream URL exceeds the limit")
    return result


def connection_fields(metadata: dict) -> dict:
    return {key: metadata[key] for key in ("host", "port", "username") if key in metadata}


async def discover_camera_resolutions(camera: dict) -> dict[str, str]:
    metadata = camera.get("onvif")
    if not metadata:
        return {}

    urls = camera_streams(camera.get("rtsp_main_stream"), camera.get("rtsp_sub_stream"), metadata)
    if not urls:
        return {}

    try:
        stored_url = next(iter(urls.values()))
        password = unquote(urlsplit(stored_url).password or "")
        settings = OnvifConnection(**connection_fields(metadata), password=password)
        async with asyncio.timeout(5):
            streams = await discover(settings)
    except ONVIF_ERRORS + (TimeoutError,):
        return {}

    resolutions = {stream.url: stream.resolution for stream in streams.values() if stream.resolution}
    return {quality: resolutions[url] for quality, url in urls.items() if url in resolutions}


async def request_keyframe(metadata: dict, quality: str, rtsp_url: str) -> None:
    try:
        # FFmpeg starts before this response is sent. Give RTSP SETUP/PLAY a head start.
        await asyncio.sleep(0.75)
        async with asyncio.timeout(5):
            password = unquote(urlsplit(rtsp_url).password or "")
            settings = OnvifConnection(**connection_fields(metadata), password=password)
            profiles = metadata.get("profiles") or {}
            profile = profiles.get(quality)
            if profile is None:
                # Cameras saved before profile tokens were stored can still request a frame.
                streams = await discover(settings)
                stream = next((stream for stream in streams.values() if stream.url == rtsp_url), None)
                if stream is None:
                    return
                profile = stream.profile()

            namespace = profile["namespace"]
            path = media_path(f"http://camera{profile['path']}")
            token = profile["token"]

            def fields(node):
                ET.SubElement(node, f"{{{namespace}}}ProfileToken").text = token

            async with camera_client(settings) as client:
                await call(client, settings, path, namespace, "SetSynchronizationPoint", fields)
    except ONVIF_ERRORS + (TimeoutError, KeyError):
        # The encoder will send its next scheduled keyframe normally.
        return


async def prepare_camera_payload(
    payload: dict, existing: dict | None = None, *, force_refresh: bool = False, require_complete: bool = False,
) -> dict:
    data = dict(payload)
    force_refresh = data.pop("refresh_onvif", False) is True or force_refresh
    if data.get("onvif") is None:
        return data

    try:
        settings = OnvifConnection.model_validate(data["onvif"])
    except ValidationError:
        raise HTTPException(422, "Проверьте адрес, порт и учётные данные ONVIF.") from None
    metadata = settings.model_dump(exclude={"password"})
    existing_onvif = existing.get("onvif") if existing else None
    preserved = None
    if existing_onvif and connection_fields(existing_onvif) == metadata and not settings.password.get_secret_value():
        preserved = {**data, "onvif": existing_onvif}
        preserved.pop("rtsp_main_stream", None)
        preserved.pop("rtsp_sub_stream", None)
        if existing_onvif.get("profiles_complete") and not force_refresh:
            return preserved
        stored_url = existing.get("rtsp_main_stream") or existing.get("rtsp_sub_stream")
        if stored_url:
            settings = OnvifConnection(**metadata, password=unquote(urlsplit(stored_url).password or ""))

    try:
        async with asyncio.timeout(15):
            streams = await discover(settings, require_complete=require_complete)
    except ONVIF_ERRORS + (TimeoutError,):
        if preserved is not None and not force_refresh:
            return preserved
        raise HTTPException(422, "Не удалось получить потоки ONVIF. Проверьте адрес, порт, доступность камеры и учётные данные.") from None

    profiles = {quality: stream.profile() for quality, stream in streams.items()}
    for quality, stream in streams.items():
        if quality.startswith("mid_"):
            profiles[quality]["rtsp_url"] = stream.url

    default = data.get("default_quality") or (existing or {}).get("default_quality")
    return {
        **data,
        "onvif": {**metadata, "profiles": profiles, "profiles_complete": True},
        "rtsp_main_stream": streams["main"].url,
        "rtsp_sub_stream": streams["sub"].url if "sub" in streams else None,
        "default_quality": default if isinstance(default, str) and default in streams else ("sub" if "sub" in streams else "main"),
    }


def camera_quality_info(camera: dict) -> dict:
    onvif = camera.get("onvif")
    profiles = (onvif or {}).get("profiles") or {}
    qualities = list(camera_streams(camera.get("rtsp_main_stream"), camera.get("rtsp_sub_stream"), onvif))
    resolutions = {
        quality: resolution
        for quality in qualities
        if isinstance(resolution := profiles.get(quality, {}).get("resolution"), str)
    }
    default = camera.get("default_quality")
    if default not in qualities:
        default = "sub" if "sub" in qualities else next(iter(qualities), "sub")
    return {"qualities": qualities, "quality_resolutions": resolutions, "default_quality": default}


def public_camera(camera: dict) -> dict:
    info = {**camera, **camera_quality_info(camera)}
    if not camera.get("onvif"):
        return info
    return {
        **info,
        "onvif": connection_fields(camera["onvif"]),
        "rtsp_main_stream": None,
        "rtsp_sub_stream": None,
    }
