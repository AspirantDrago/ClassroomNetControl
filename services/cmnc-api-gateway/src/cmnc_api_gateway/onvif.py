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


async def discover(settings: OnvifConnection) -> tuple[MediaStream, MediaStream | None]:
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
                video_profiles = [profile for profile in profiles if profile_rank(profile)[0] > 0]
                profiles = video_profiles or profiles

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

                if profiles:
                    main = await stream(profiles[0])
                    sub = await stream(profiles[-1]) if len(profiles) > 1 else None
                    if main:
                        return main, sub if sub and sub.url != main.url else None
                    if sub:
                        return sub, None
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

    urls = {
        quality: camera[f"rtsp_{quality}_stream"]
        for quality in ("main", "sub")
        if camera.get(f"rtsp_{quality}_stream")
    }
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

    resolutions = {stream.url: stream.resolution for stream in streams if stream and stream.resolution}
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
                stream = next((stream for stream in streams if stream and stream.url == rtsp_url), None)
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


async def prepare_camera_payload(payload: dict, existing: dict | None = None) -> dict:
    if "onvif" not in payload or payload["onvif"] is None:
        return payload

    try:
        settings = OnvifConnection.model_validate(payload["onvif"])
    except ValidationError:
        raise HTTPException(422, "Проверьте адрес, порт и учётные данные ONVIF.") from None
    metadata = settings.model_dump(exclude={"password"})
    data = {**payload, "onvif": metadata}
    preserved = None
    existing_onvif = existing.get("onvif") if existing else None
    if existing_onvif and connection_fields(existing_onvif) == metadata and not settings.password.get_secret_value():
        preserved = {**data, "onvif": existing_onvif}
        preserved.pop("rtsp_main_stream", None)
        preserved.pop("rtsp_sub_stream", None)
        profiles = existing_onvif.get("profiles") or {}
        if profiles and all("resolution" in profile for profile in profiles.values()):
            return preserved
        stored_url = existing.get("rtsp_main_stream") or existing.get("rtsp_sub_stream")
        if not stored_url:
            return preserved
        password = unquote(urlsplit(stored_url).password or "")
        settings = OnvifConnection(**metadata, password=password)

    try:
        async with asyncio.timeout(15):
            main, sub = await discover(settings)
    except ONVIF_ERRORS + (TimeoutError,):
        if preserved is not None:
            return preserved
        raise HTTPException(422, "Не удалось получить потоки ONVIF. Проверьте адрес, порт, доступность камеры и учётные данные.") from None
    if preserved is not None:
        discovered = {stream.url: stream.profile() for stream in (main, sub) if stream}
        profiles = dict(existing_onvif.get("profiles") or {})
        for quality in ("main", "sub"):
            stream_url = existing.get(f"rtsp_{quality}_stream")
            if stream_url in discovered:
                profiles[quality] = discovered[stream_url]
        return {**preserved, "onvif": {**existing_onvif, "profiles": profiles}}

    profiles = {"main": main.profile()}
    if sub:
        profiles["sub"] = sub.profile()
    return {
        **data,
        "onvif": {**metadata, "profiles": profiles},
        "rtsp_main_stream": main.url,
        "rtsp_sub_stream": sub.url if sub else None,
        "default_quality": "sub" if sub else "main",
    }


def public_camera(camera: dict) -> dict:
    if not camera.get("onvif"):
        return camera
    qualities = [quality for quality in ("main", "sub") if camera.get(f"rtsp_{quality}_stream")]
    return {
        **camera,
        "onvif": connection_fields(camera["onvif"]),
        "rtsp_main_stream": None,
        "rtsp_sub_stream": None,
        "qualities": qualities,
    }
