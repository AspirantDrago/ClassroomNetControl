import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from time import monotonic
from typing import Literal
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from cmnc_api_gateway.onvif import (
    DEVICE, MEDIA, MEDIA2, SCHEMA, ONVIF_ERRORS, OnvifConnection, OnvifError,
    call, camera_client, connection_fields, elements, media_path, profile_rank, value,
)

from cmnc_contracts.camera_streams import camera_streams

PTZ = "http://www.onvif.org/ver20/ptz/wsdl"
DEVICE_PATH = "/onvif/device_service"
CameraAction = Literal["up", "down", "left", "right", "zoom_in", "zoom_out", "home", "save_home", "light"]
VECTORS = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0), "zoom_in": (1,), "zoom_out": (-1,)}


class UnsupportedControl(Exception):
    pass


@dataclass
class ControlTarget:
    ptz_path: str | None = None
    token: str = ""
    pan_tilt: str | None = None
    zoom: str | None = None
    home: bool = False
    save_home: bool = False
    lamp_namespace: str | None = None
    lamp_on: str = ""
    lamp_off: str = ""
    light_on: bool | None = None

    def capabilities(self) -> dict:
        return {
            "pan_tilt": self.pan_tilt is not None, "zoom": self.zoom is not None,
            "home": self.home, "save_home": self.save_home,
            "light": self.lamp_namespace is not None, "light_on": self.light_on,
        }


# Short-lived cache avoids discovery on each key press. It only stores camera-advertised capabilities.
targets: OrderedDict[tuple, tuple[float, ControlTarget]] = OrderedDict()


def fields(namespace, **values):
    def write(node):
        for name, text in values.items():
            ET.SubElement(node, f"{{{namespace}}}{name}").text = text
    return write


def find(node, name):
    return next(elements(node, name), None) if node is not None else None


def service_path(address):
    try:
        return media_path(address)
    except ONVIF_ERRORS:
        return None


def lamp_commands(advertised):
    commands = {cmd.casefold(): cmd for cmd in advertised}
    if "tt:irlamp" in commands:
        return "tt:IRLamp|On", "tt:IRLamp|Off"
    for on, off in (("tt:irlamp|on", "tt:irlamp|off"), ("irlamp|on", "irlamp|off"), ("irlampon", "irlampoff")):
        if on in commands and off in commands:
            return commands[on], commands[off]
    return None


async def receive(request, path, namespace, operation, payload=None):
    if path:
        try:
            return await request(path, namespace, operation, payload)
        except ONVIF_ERRORS:
            pass
    return None


async def discover_controls(request, profile_metadata: dict, quality: str) -> ControlTarget:
    services, device = await asyncio.gather(
        receive(request, DEVICE_PATH, DEVICE, "GetServices", fields(DEVICE, IncludeCapability="false")),
        receive(request, DEVICE_PATH, DEVICE, "GetServiceCapabilities"),
    )
    paths = {}
    capabilities = None
    if services is not None:
        for service in elements(services, "Service"):
            paths[value(service, "Namespace")] = service_path(value(service, "XAddr"))
    if not paths.get(PTZ):
        capabilities = await receive(request, DEVICE_PATH, DEVICE, "GetCapabilities", fields(DEVICE, Category="All"))
        for name, namespace in (("PTZ", PTZ), ("Media", MEDIA)):
            service = find(capabilities, name)
            if service is not None:
                paths[namespace] = paths.get(namespace) or service_path(value(service, "XAddr"))

    result = ControlTarget()
    capability = find(device, "Capabilities")
    if capability is not None:
        advertised = capability.get("AuxiliaryCommands", "").split()
        advertised += [element.text or "" for element in elements(capability, "AuxiliaryCommands")]
        lamp = lamp_commands(advertised)
        if lamp:
            result.lamp_namespace = DEVICE
            result.lamp_on, result.lamp_off = lamp

    ptz_path = paths.get(PTZ)
    if not ptz_path:
        if services is None and device is None and capabilities is None:
            raise OnvifError("Camera did not report capabilities")
        return result

    # Match the video profile for this quality. Legacy cameras use the same ranking as stream discovery.
    stored = profile_metadata.get(quality, {})
    namespaces = (MEDIA, MEDIA2) if stored.get("namespace") == MEDIA else (MEDIA2, MEDIA)
    for namespace in namespaces:
        profiles = await receive(request, paths.get(namespace), namespace, "GetProfiles",
                                 fields(namespace, Type="All") if namespace == MEDIA2 else None)
        if profiles is None:
            continue
        profiles = sorted(
            (profile for profile in elements(profiles, "Profiles") if profile.get("token")),
            key=profile_rank, reverse=True,
        )
        if not profiles:
            continue
        selected = next((profile for profile in profiles if profile.get("token") == stored.get("token")), None)
        if selected is None:
            if quality.startswith("mid_"):
                continue
            video_profiles = [profile for profile in profiles if profile_rank(profile)[0] > 0] or profiles
            selected = video_profiles[-1 if quality == "sub" else 0]
        config = find(selected, "PTZ") if namespace == MEDIA2 else find(selected, "PTZConfiguration")
        if config is None:
            continue
        token = value(config, "NodeToken")
        if not token and config.get("token"):
            config_response = await receive(request, ptz_path, PTZ, "GetConfiguration", fields(PTZ, PTZConfigurationToken=config.get("token")))
            configuration = find(config_response, "PTZConfiguration")
            if configuration is not None:
                token = value(configuration, "NodeToken")
        if not token:
            continue
        node_response = await receive(request, ptz_path, PTZ, "GetNode", fields(PTZ, NodeToken=token))
        node = find(node_response, "PTZNode")
        if node is None:
            continue

        def movement(relative, continuous):
            if find(node, relative) is not None:
                return "RelativeMove"
            if find(node, continuous) is not None:
                return "ContinuousMove"
            return None

        result.ptz_path = ptz_path
        result.token = selected.attrib["token"]
        result.pan_tilt = movement("RelativePanTiltTranslationSpace", "ContinuousPanTiltVelocitySpace")
        result.zoom = movement("RelativeZoomTranslationSpace", "ContinuousZoomVelocitySpace")
        result.home = value(node, "HomeSupported").lower() in {"1", "true"}
        result.save_home = result.home and (node.get("FixedHomePosition") or value(node, "FixedHomePosition")).lower() not in {"1", "true"}
        if not result.lamp_namespace:
            lamp = lamp_commands([element.text or "" for element in elements(node, "AuxiliaryCommands")])
            if lamp:
                result.lamp_namespace = PTZ
                result.lamp_on, result.lamp_off = lamp
        break
    return result


async def control_target(camera: dict, key: tuple, quality: str, request) -> ControlTarget:
    cached = targets.get(key)
    if cached and cached[0] > monotonic():
        targets.move_to_end(key)
        return cached[1]
    result = await discover_controls(request, camera["onvif"].get("profiles") or {}, quality)
    result.light_on = next(
        (target.light_on for other, (_, target) in targets.items()
         if other[:2] == key[:2] and target.light_on is not None),
        None,
    )
    targets[key] = monotonic() + 300, result
    targets.move_to_end(key)
    if len(targets) > 256:
        targets.popitem(last=False)
    return result


async def operate(request, target: ControlTarget, action: CameraAction, light_on: bool | None):
    if action == "light" and target.lamp_namespace and light_on is not None:
        command = target.lamp_on if light_on else target.lamp_off
        if target.lamp_namespace == DEVICE:
            await request(DEVICE_PATH, DEVICE, "SendAuxiliaryCommand", fields(DEVICE, AuxiliaryCommand=command))
        else:
            await request(target.ptz_path, PTZ, "SendAuxiliaryCommand",
                          fields(PTZ, ProfileToken=target.token, AuxiliaryData=command))
        target.light_on = light_on
        return

    if not target.ptz_path:
        raise UnsupportedControl
    if action in {"home", "save_home"}:
        if not (target.save_home if action == "save_home" else target.home):
            raise UnsupportedControl
        await request(target.ptz_path, PTZ, "SetHomePosition" if action == "save_home" else "GotoHomePosition",
                      fields(PTZ, ProfileToken=target.token))
        return

    vector = VECTORS.get(action)
    if vector is None:
        raise UnsupportedControl
    zoom = len(vector) == 1
    operation = target.zoom if zoom else target.pan_tilt
    if operation is None:
        raise UnsupportedControl
    relative = operation == "RelativeMove"

    def move_fields(node):
        fields(PTZ, ProfileToken=target.token)(node)
        container = ET.SubElement(node, f"{{{PTZ}}}{'Translation' if relative else 'Velocity'}")
        scale = 0.08 if relative else 0.35
        coordinates = {axis: str(component * scale) for axis, component in zip(("x", "y"), vector)}
        ET.SubElement(container, f"{{{SCHEMA}}}{'Zoom' if zoom else 'PanTilt'}", coordinates)
        if not relative:
            fields(PTZ, Timeout="PT1S")(node)

    await request(target.ptz_path, PTZ, operation, move_fields)


async def camera_control(camera: dict, quality: str, action: CameraAction | None = None, light_on: bool | None = None) -> dict:
    streams = camera_streams(camera.get("rtsp_main_stream"), camera.get("rtsp_sub_stream"), camera["onvif"])
    source = streams.get(quality) or next(iter(streams.values()), "")
    password = unquote(urlsplit(source).password or "")
    settings = OnvifConnection(**connection_fields(camera["onvif"]), password=password)
    signature = repr((camera["onvif"], camera.get("rtsp_main_stream"), camera.get("rtsp_sub_stream")))
    key = (camera["id"], sha256(signature.encode()).digest(), quality)
    async with camera_client(settings) as client:
        request = partial(call, client, settings)
        async with asyncio.timeout(12):
            target = await control_target(camera, key, quality, request)
            if action is not None:
                await operate(request, target, action, light_on)
            if action == "light":
                for other, (_, cached) in targets.items():
                    if other[:2] == key[:2]:
                        cached.light_on = target.light_on
            return target.capabilities()
