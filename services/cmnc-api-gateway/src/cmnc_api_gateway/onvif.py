"""Resolve a camera's ONVIF media profiles into URLs for the existing RTSP player."""

import asyncio
import base64
import hashlib
import ipaddress
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit, urlunsplit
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


async def discover(settings: OnvifConnection) -> tuple[str, str | None]:
    origin = f"http://{authority(settings.host)}:{settings.port}"
    device_path = "/onvif/device_service"
    auth = httpx.DigestAuth(settings.username, settings.password.get_secret_value()) if settings.username else None

    async with httpx.AsyncClient(auth=auth, follow_redirects=False, trust_env=False, timeout=3) as client:
        async def call(path: str, ns: str, action: str, fields=None):
            operation = ET.Element(f"{{{ns}}}{action}")
            if fields is not None:
                fields(operation)
            body = envelope(operation, settings)
            headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{ns}/{action}"'}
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

        services = {}
        errors = (httpx.HTTPError, ET.ParseError, ValueError, OnvifError)
        try:
            response = await call(device_path, DEVICE, "GetServices",
                lambda node: setattr(ET.SubElement(node, f"{{{DEVICE}}}IncludeCapability"), "text", "false"))
            for service in elements(response, "Service"):
                ns = value(service, "Namespace")
                if ns in (MEDIA, MEDIA2):
                    services[ns] = media_path(value(service, "XAddr"))
        except errors:
            pass
        if not services:
            response = await call(device_path, DEVICE, "GetCapabilities",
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

                response = await call(path, ns, "GetProfiles", profile_fields)
                profiles = sorted(
                    (profile for profile in elements(response, "Profiles") if profile.get("token")),
                    key=profile_rank, reverse=True,
                )
                video_profiles = [profile for profile in profiles if profile_rank(profile)[0] > 0]
                profiles = video_profiles or profiles

                async def stream(profile: ET.Element) -> str | None:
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
                        result = await call(path, ns, "GetStreamUri", stream_fields)
                        return rtsp_on_camera(value(result, "Uri"), settings)
                    except errors:
                        return None

                if profiles:
                    main = await stream(profiles[0])
                    sub = await stream(profiles[-1]) if len(profiles) > 1 else None
                    if main or sub:
                        return (main or sub), sub if main and sub != main else None
            except errors:
                continue
    raise OnvifError("Camera has no usable ONVIF video profiles")


def media_path(url: str) -> str:
    parsed = urlsplit(url)
    # Use the configured camera origin, even when XAddr advertises another host.
    if parsed.scheme not in {"http", "https"} or not parsed.path.startswith("/") or parsed.path.startswith("//"):
        raise OnvifError("Invalid ONVIF media endpoint")
    return urlunsplit(("", "", parsed.path, parsed.query, ""))


def profile_rank(profile: ET.Element) -> tuple[int, int]:
    resolution = next(elements(profile, "Resolution"), None)
    try:
        area = int(value(resolution, "Width")) * int(value(resolution, "Height")) if resolution is not None else 0
        bitrate = int(value(profile, "BitrateLimit") or 0)
        return area, bitrate
    except ValueError:
        return 0, 0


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


async def prepare_camera_payload(payload: dict, existing: dict | None = None) -> dict:
    if "onvif" not in payload or payload["onvif"] is None:
        return payload

    try:
        settings = OnvifConnection.model_validate(payload["onvif"])
    except ValidationError:
        raise HTTPException(422, "Проверьте адрес, порт и учётные данные ONVIF.") from None
    metadata = settings.model_dump(exclude={"password"})
    data = {**payload, "onvif": metadata}
    if existing and existing.get("onvif") == metadata and not settings.password.get_secret_value():
        data.pop("rtsp_main_stream", None)
        data.pop("rtsp_sub_stream", None)
        return data

    try:
        async with asyncio.timeout(15):
            main, sub = await discover(settings)
    except (TimeoutError, httpx.HTTPError, ValueError, ET.ParseError, OnvifError):
        raise HTTPException(422, "Не удалось получить потоки ONVIF. Проверьте адрес, порт, доступность камеры и учётные данные.") from None
    return {**data, "rtsp_main_stream": main, "rtsp_sub_stream": sub, "default_quality": "sub" if sub else "main"}


def public_camera(camera: dict) -> dict:
    if not camera.get("onvif"):
        return camera
    qualities = [quality for quality in ("main", "sub") if camera.get(f"rtsp_{quality}_stream")]
    return {**camera, "rtsp_main_stream": None, "rtsp_sub_stream": None, "qualities": qualities}
