import re

CAMERA_QUALITY_PATTERN = r"^(?:main|sub|mid_[0-9a-f]{12})$"


def camera_streams(
    main: str | None,
    sub: str | None,
    onvif: dict | None,
) -> dict[str, str]:
    streams = {}
    if isinstance(main, str) and main:
        streams["main"] = main
    for quality, profile in ((onvif or {}).get("profiles") or {}).items():
        if quality.startswith("mid_") and re.fullmatch(CAMERA_QUALITY_PATTERN, quality) and isinstance(profile, dict):
            url = profile.get("rtsp_url")
            if isinstance(url, str) and url.startswith(("rtsp://", "rtsps://")):
                streams[quality] = url
    if isinstance(sub, str) and sub:
        streams["sub"] = sub
    return streams
