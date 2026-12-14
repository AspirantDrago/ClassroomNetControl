import asyncio
import re
from collections import defaultdict
from functools import partial
from urllib.parse import unquote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from cmnc_api_gateway.onvif import (
    DEVICE, MEDIA, MEDIA2, SCHEMA, ONVIF_ERRORS, OnvifConnection, call, camera_client,
    connection_fields, elements, media_path, value,
)

DEVICE_PATH = "/onvif/device_service"
SERVICES = {
    "device": (DEVICE, "Устройство", """
        GetDeviceInformation GetScopes GetSystemDateAndTime GetGeoLocation GetUsers
        GetSystemUris GetStorageConfigurations GetCertificatesStatus
    """),
    "network": (DEVICE, "Сеть", """
        GetHostname GetNetworkInterfaces GetNetworkProtocols GetNetworkDefaultGateway
        GetDNS GetNTP GetDynamicDNS GetDiscoveryMode GetRemoteDiscoveryMode
        GetDPAddresses GetZeroConfiguration GetIPAddressFilter
        GetDot11Capabilities GetDot1XConfigurations GetHashingAlgorithm
    """),
    "media": (MEDIA, "Потоки и профили Media", """
        GetProfiles GetVideoSources GetVideoSourceConfigurations GetVideoEncoderConfigurations
        GetAudioSources GetAudioSourceConfigurations GetAudioEncoderConfigurations
        GetAudioOutputConfigurations GetAudioDecoderConfigurations GetMetadataConfigurations
        GetVideoAnalyticsConfigurations
    """),
    "media2": (MEDIA2, "Потоки и профили Media2", """
        GetProfiles GetVideoSourceConfigurations GetVideoEncoderConfigurations
        GetAudioSourceConfigurations GetAudioEncoderConfigurations GetAudioOutputConfigurations
        GetAudioDecoderConfigurations GetMetadataConfigurations
    """),
    "imaging": ("http://www.onvif.org/ver20/imaging/wsdl", "Изображение и фокус", ""),
    "ptz": ("http://www.onvif.org/ver20/ptz/wsdl", "Поворот, наклон и зум", "GetNodes GetConfigurations"),
    "events": ("http://www.onvif.org/ver10/events/wsdl", "События", "GetEventProperties GetEventBrokers"),
    "analytics": ("http://www.onvif.org/ver20/analytics/wsdl", "Видеоаналитика", ""),
    "deviceio": ("http://www.onvif.org/ver10/deviceio/wsdl", "Входы и выходы", """
        GetVideoSources GetVideoOutputs GetAudioSources GetAudioOutputs
        GetRelayOutputs GetDigitalInputs GetSerialPorts
    """),
    "recording": ("http://www.onvif.org/ver10/recording/wsdl", "Запись", "GetRecordings GetRecordingJobs"),
    "search": ("http://www.onvif.org/ver10/search/wsdl", "Архив", "GetRecordingSummary"),
    "replay": ("http://www.onvif.org/ver10/replay/wsdl", "Воспроизведение архива", "GetReplayConfiguration"),
    "thermal": ("http://www.onvif.org/ver10/thermal/wsdl", "Тепловизор", ""),
    "receiver": ("http://www.onvif.org/ver10/receiver/wsdl", "Входящие потоки", "GetReceivers"),
    "display": ("http://www.onvif.org/ver10/display/wsdl", "Видеовыход", ""),
    "schedule": ("http://www.onvif.org/ver10/schedule/wsdl", "Расписания", "GetScheduleList"),
    "action": ("http://www.onvif.org/ver10/actionengine/wsdl", "Автоматизация", "GetActions GetActionTriggers"),
    "security": ("http://www.onvif.org/ver10/advancedsecurity/wsdl", "Безопасность", ""),
    "applications": ("http://www.onvif.org/ver10/appmgmt/wsdl", "Приложения", "GetApplications"),
    "uplink": ("http://www.onvif.org/ver10/uplink/wsdl", "Исходящие подключения", "GetUplinks"),
}
LEGACY_SERVICES = {
    "Media": "media", "Imaging": "imaging", "PTZ": "ptz", "Events": "events",
    "Analytics": "analytics", "DeviceIO": "deviceio", "Recording": "recording",
    "Search": "search", "Replay": "replay", "Receiver": "receiver", "Display": "display",
}
PRIVATE_FIELD = re.compile(
    r"password|passphrase|privatekey|secret|credential|accesstoken|refreshtoken|"
    r"authorization|^key$|^psk$|^pin$|^binary$|^include$|^certificate$|^systemlog$|^supportinformation$",
    re.IGNORECASE,
)
URI = re.compile(r"[a-z][a-z0-9+.-]*://[^\s<>]+", re.IGNORECASE)


def local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def safe_text(text: str, password: str) -> str:
    def strip_uri(match: re.Match) -> str:
        try:
            uri = urlsplit(match[0])
            return urlunsplit((uri.scheme, uri.netloc.rsplit("@", 1)[-1], uri.path, "", ""))
        except ValueError:
            return "[адрес скрыт]"

    text = URI.sub(strip_uri, text)
    if password and text == password:
        return "[скрыто]"
    if len(password) >= 4:
        text = text.replace(password, "[скрыто]")
    return text


def structured_data(response: ET.Element, password: str) -> dict:
    def node_data(node: ET.Element, depth: int) -> object:
        if depth >= 32:
            return "[достигнут предел вложенности]"
        fields = {}
        for key, text in node.attrib.items():
            name = local_name(key)
            if not PRIVATE_FIELD.search(name):
                fields[f"@{name}"] = safe_text(text, password)

        children = defaultdict(list)
        for child in node:
            name = local_name(child.tag)
            if not PRIVATE_FIELD.search(name):
                children[name].append(node_data(child, depth + 1))
        fields.update({key: items[0] if len(items) == 1 else items for key, items in children.items()})

        text = (node.text or "").strip()
        if not fields:
            return safe_text(text, password)
        if text:
            fields["#text"] = safe_text(text, password)
        return fields

    body = next(elements(response, "Body"), response)
    return node_data(body, 0) if len(body) else {}


async def collect_camera_info(camera: dict) -> dict:
    metadata = camera["onvif"]
    source = camera.get("rtsp_main_stream") or camera.get("rtsp_sub_stream") or ""
    password = unquote(urlsplit(source).password or "")
    settings = OnvifConnection(**connection_fields(metadata), password=password)
    sections = defaultdict(list)
    failed = 0
    truncated = False
    semaphore = asyncio.Semaphore(4)

    async with camera_client(settings) as client:
        request = partial(call, client, settings)

        async def collect(group, namespace, path, operation, fields=None, target=None):
            nonlocal failed
            try:
                async with semaphore:
                    async with asyncio.timeout(3):
                        response = await request(path, namespace, operation, fields)
            except ONVIF_ERRORS + (TimeoutError,):
                failed += 1
                return None
            sections[group].append({
                "operation": operation,
                "target": safe_text(target, password) if target else None,
                "data": structured_data(response, password),
            })
            return response

        def field(namespace, name, text):
            return lambda node: setattr(ET.SubElement(node, f"{{{namespace}}}{name}"), "text", text)

        def path_of(address):
            try:
                return media_path(address)
            except ONVIF_ERRORS:
                return None

        def add_query(jobs, group, operation, param, tokens):
            nonlocal truncated
            namespace, title, _ = SERVICES[group]
            path = paths.get(namespace)
            if not path:
                return
            tokens = list(dict.fromkeys(token for token in tokens if token))
            if len(tokens) > 16:
                truncated = True
            for token in tokens[:16]:
                jobs.append(collect(title, namespace, path, operation, field(namespace, param, token), token))

        try:
            async with asyncio.timeout(18):
                inventory, capabilities = await asyncio.gather(
                    collect("Устройство", DEVICE, DEVICE_PATH, "GetServices",
                            field(DEVICE, "IncludeCapability", "true")),
                    collect("Устройство", DEVICE, DEVICE_PATH, "GetCapabilities",
                            field(DEVICE, "Category", "All")),
                )
                paths = {DEVICE: DEVICE_PATH}
                if inventory is not None:
                    for service in elements(inventory, "Service"):
                        address = path_of(value(service, "XAddr"))
                        if address:
                            paths[value(service, "Namespace")] = address
                if capabilities is not None:
                    for tag, group in LEGACY_SERVICES.items():
                        endpoint = next(elements(capabilities, tag), None)
                        if endpoint is not None:
                            address = path_of(value(endpoint, "XAddr"))
                            if address:
                                paths.setdefault(SERVICES[group][0], address)
                for profile in (metadata.get("profiles") or {}).values():
                    address = path_of(f"http://camera{profile.get('path', '')}")
                    if address:
                        paths.setdefault(profile.get("namespace"), address)

                jobs = []
                indexed = []
                for key, (namespace, group, operations) in SERVICES.items():
                    path = paths.get(namespace)
                    if not path:
                        continue
                    if key != "network":
                        jobs.append(collect(group, namespace, path, "GetServiceCapabilities"))
                        indexed.append((key, "GetServiceCapabilities"))
                    for operation in operations.split():
                        fields = field(namespace, "Type", "All") if key == "media2" and operation == "GetProfiles" else None
                        jobs.append(collect(group, namespace, path, operation, fields))
                        indexed.append((key, operation))
                replies = dict(zip(indexed, await asyncio.gather(*jobs)))

                def tokens(keys, tag, attr):
                    for key in keys:
                        response = replies.get(key)
                        if response is not None:
                            for node in elements(response, tag):
                                yield node.get(attr)

                media_groups = ("media", "media2")
                profile_keys = [(service, "GetProfiles") for service in media_groups]
                source_tokens = list(tokens([("media", "GetVideoSources"), ("deviceio", "GetVideoSources")], "VideoSources", "token"))
                video_source_keys = [(service, "GetVideoSourceConfigurations") for service in media_groups]
                for key in video_source_keys + profile_keys:
                    result = replies.get(key)
                    if result is not None:
                        source_tokens.extend(node.text for node in elements(result, "SourceToken"))
                profile_tokens = list(tokens(profile_keys, "Profiles", "token"))

                jobs = []
                for operation in ("GetImagingSettings", "GetOptions", "GetStatus", "GetMoveOptions", "GetPresets", "GetCurrentPreset"):
                    add_query(jobs, "imaging", operation, "VideoSourceToken", source_tokens)
                for operation in ("GetStatus", "GetPresets", "GetPresetTours"):
                    add_query(jobs, "ptz", operation, "ProfileToken", profile_tokens)
                add_query(jobs, "thermal", "GetConfiguration", "VideoSourceToken", source_tokens)
                add_query(jobs, "thermal", "GetConfigurationOptions", "VideoSourceToken", source_tokens)
                for key in media_groups:
                    namespace, title, _ = SERVICES[key]
                    if namespace not in paths:
                        continue
                    media_tokens = list(tokens([(key, "GetProfiles")], "Profiles", "token"))
                    add_query(jobs, key, "GetSnapshotUri", "ProfileToken", media_tokens)
                    for token in media_tokens[:16]:
                        def stream_fields(node, namespace=namespace, token=token):
                            if namespace == MEDIA2:
                                field(namespace, "Protocol", "RTSP")(node)
                            else:
                                setup = ET.SubElement(node, f"{{{namespace}}}StreamSetup")
                                field(SCHEMA, "Stream", "RTP-Unicast")(setup)
                                transport = ET.SubElement(setup, f"{{{SCHEMA}}}Transport")
                                field(SCHEMA, "Protocol", "RTSP")(transport)
                            field(namespace, "ProfileToken", token)(node)

                        jobs.append(collect(title, namespace, paths[namespace], "GetStreamUri", stream_fields, token))
                    config_tokens = list(tokens([(key, "GetVideoSourceConfigurations")], "Configurations", "token"))
                    operation = "GetVideoEncoderInstances" if key == "media2" else "GetGuaranteedNumberOfVideoEncoderInstances"
                    add_query(jobs, key, operation, "ConfigurationToken", config_tokens)
                analytics_tokens = list(tokens([("media", "GetVideoAnalyticsConfigurations")], "Configurations", "token"))
                for operation in ("GetSupportedAnalyticsModules", "GetAnalyticsModules", "GetSupportedRules", "GetRules"):
                    add_query(jobs, "analytics", operation, "ConfigurationToken", analytics_tokens)
                recordings = replies.get(("recording", "GetRecordings"))
                if recordings is not None:
                    recording_tokens = [node.text for node in elements(recordings, "RecordingToken")]
                    add_query(jobs, "recording", "GetRecordingConfiguration", "RecordingToken", recording_tokens)
                    add_query(jobs, "search", "GetRecordingInformation", "RecordingToken", recording_tokens)
                recording_jobs = replies.get(("recording", "GetRecordingJobs"))
                if recording_jobs is not None:
                    job_tokens = [node.text for node in elements(recording_jobs, "JobToken")]
                    add_query(jobs, "recording", "GetRecordingJobState", "JobToken", job_tokens)
                await asyncio.gather(*jobs)
        except TimeoutError:
            truncated = True

    if not sections:
        raise ValueError("No ONVIF data")
    return {
        "sections": [
            {
                "name": name,
                "entries": sorted(sections[name], key=lambda entry: (entry["operation"], entry["target"] or "")),
            }
            for _, name, _ in SERVICES.values() if sections.get(name)
        ],
        "unavailable_requests": failed,
        "partial": truncated,
    }
