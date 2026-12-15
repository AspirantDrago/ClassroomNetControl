import type { CameraQuality } from "../api";

export function cameraQualityLabel(quality: CameraQuality, resolution?: string, qualities: CameraQuality[] = []): string {
    let label = quality === "main" ? "Высокое" : quality === "sub" ? "Низкое" : "Среднее";
    if (quality.startsWith("mid_")) {
        const intermediate = qualities.filter((item) => item.startsWith("mid_"));
        if (intermediate.length > 1) label += ` ${intermediate.indexOf(quality) + 1}`;
    }
    return resolution ? `${label} · ${resolution}` : label;
}
