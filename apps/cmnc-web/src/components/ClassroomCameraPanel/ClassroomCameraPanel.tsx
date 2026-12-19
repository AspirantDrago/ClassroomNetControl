import { useEffect, useMemo, useRef, useState } from "react";

import {
    type CameraQuality,
    type ClassroomCamera,
    extractErrorDetail,
    getClassroomCameraResolutions,
    getClassroomCameraLink,
} from "../../api";
import { CameraInformationDialog } from "./CameraInformationDialog";
import { CameraPtzControls } from "./CameraPtzControls";
import { cameraQualityLabel } from "../../config/cameraQuality";
import { copyText } from "../../clipboard";
import { useNotify } from "../Notifications/notificationContext";
import { useCameraWebRtc } from "./cameraWebRtc";
import "./ClassroomCameraPanel.css";

type ClassroomCameraPanelProps = {
    classroomId: number;
    camera: ClassroomCamera;
    canViewInformation?: boolean;
    canControlOnvif?: boolean;
};

function requestFullscreen(element: HTMLElement, video?: HTMLVideoElement): Promise<void> | void {
    const fullscreenElement = element as HTMLElement & {
        webkitRequestFullscreen?: () => Promise<void> | void;
        msRequestFullscreen?: () => Promise<void> | void;
    };

    if (fullscreenElement.requestFullscreen) {
        return fullscreenElement.requestFullscreen();
    }

    if (fullscreenElement.webkitRequestFullscreen) {
        return fullscreenElement.webkitRequestFullscreen();
    }

    if (fullscreenElement.msRequestFullscreen) {
        return fullscreenElement.msRequestFullscreen();
    }

    const nativeVideo = video as (HTMLVideoElement & {webkitEnterFullscreen?: () => void}) | undefined;
    return nativeVideo?.webkitEnterFullscreen?.();
}

export function ClassroomCameraPanel({
    classroomId,
    camera,
    canViewInformation = false,
    canControlOnvif = false,
}: ClassroomCameraPanelProps) {
    const notify = useNotify();
    const [openingCameraLink, setOpeningCameraLink] = useState(false);
    const videoRef = useRef<HTMLVideoElement | null>(null);
    const stageRef = useRef<HTMLDivElement>(null);
    const showPtz = camera.onvif && canControlOnvif;
    const isMutedRef = useRef(true);

    const defaultQuality = useMemo<CameraQuality | null>(() => {
        if (camera.qualities.includes(camera.default_quality)) {
            return camera.default_quality;
        }

        if (camera.qualities.includes("sub")) {
            return "sub";
        }

        if (camera.qualities.includes("main")) {
            return "main";
        }

        return null;
    }, [camera.default_quality, camera.qualities]);

    const [isOpen, setIsOpen] = useState(false);
    const [informationOpen, setInformationOpen] = useState(false);
    const [fps, setFps] = useState(0);
    const [discoveredResolutions, setDiscoveredResolutions] = useState<Partial<Record<CameraQuality, string>>>({});
    const [playbackResolutions, setPlaybackResolutions] = useState<Partial<Record<CameraQuality, string>>>({});
    const [isMuted, setIsMuted] = useState(true);
    const [qualitySelection, setQualitySelection] = useState({defaultQuality, selected: defaultQuality});
    const selectedQuality = qualitySelection.defaultQuality === defaultQuality ? qualitySelection.selected : defaultQuality;
    if (qualitySelection.defaultQuality !== defaultQuality) {
        setQualitySelection({defaultQuality, selected: defaultQuality});
    }
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        isMutedRef.current = isMuted;

        if (videoRef.current) {
            videoRef.current.muted = isMuted;
        }
    }, [isMuted]);

    const needsResolutions = camera.onvif && camera.qualities.some(
        (quality) => !camera.quality_resolutions?.[quality] && !discoveredResolutions[quality],
    );
    useEffect(() => {
        if (!isOpen || !needsResolutions || camera.id === null) {
            return;
        }

        const controller = new AbortController();
        void getClassroomCameraResolutions(classroomId, camera.id, controller.signal)
            .then((resolutions) => {
                if (!controller.signal.aborted) {
                    setDiscoveredResolutions(resolutions);
                }
            })
            .catch(() => {
                // Playback can still provide the dimensions of the active stream.
            });
        return () => controller.abort();
    }, [camera.id, classroomId, isOpen, needsResolutions]);

    const playback = useCameraWebRtc(videoRef, classroomId, camera.id, selectedQuality, isOpen && camera.enabled);
    const sessionQuality = playback.phase === "playing" ? selectedQuality : null;

    useEffect(() => {
        const video = videoRef.current;
        if (!isOpen || !video || !sessionQuality) return;

        const updateResolution = () => {
            const {videoWidth, videoHeight} = video;
            if (videoWidth && videoHeight) {
                const resolution = `${videoWidth}×${videoHeight}`;
                setPlaybackResolutions((current) => current[sessionQuality] === resolution
                    ? current
                    : {...current, [sessionQuality]: resolution});
            }
        };
        video.addEventListener("resize", updateResolution);
        video.addEventListener("loadeddata", updateResolution);
        video.addEventListener("playing", updateResolution);
        updateResolution();

        const presentedFrames = () => {
            if (!video.getVideoPlaybackQuality) {
                return 0;
            }
            const {totalVideoFrames, droppedVideoFrames} = video.getVideoPlaybackQuality();
            return totalVideoFrames - droppedVideoFrames;
        };
        let previousFrames = presentedFrames();
        let measuredAt = performance.now();
        const timer = window.setInterval(() => {
            updateResolution();
            const now = performance.now();
            const frames = presentedFrames();
            setFps(Math.round(Math.max(0, frames - previousFrames) * 1000 / (now - measuredAt)));
            previousFrames = frames;
            measuredAt = now;
        }, 1000);

        return () => {
            window.clearInterval(timer);
            setFps(0);
            video.removeEventListener("resize", updateResolution);
            video.removeEventListener("loadeddata", updateResolution);
            video.removeEventListener("playing", updateResolution);
        };
    }, [isOpen, sessionQuality]);

    if (!camera.enabled || camera.id === null || selectedQuality === null) {
        return null;
    }

    const hasQualityChoice = camera.qualities.length > 1;
    const resolutions = {...playbackResolutions, ...discoveredResolutions, ...camera.quality_resolutions};

    function togglePanel() {
        setError(null);
        setIsOpen((value) => !value);
    }

    function handleQualityChange(value: string) {
        const quality = camera.qualities.find((quality) => quality === value);
        if (!quality) return;
        setError(null);
        setQualitySelection({defaultQuality, selected: quality});
    }

    async function handleCameraLink(kind: "web" | "rtsp") {
        if (camera.id === null || selectedQuality === null || openingCameraLink) return;
        let cameraTab: Window | null = null;
        setOpeningCameraLink(true);
        try {
            if (kind === "web") {
                cameraTab = window.open("about:blank", "_blank");
                if (!cameraTab) throw new Error("Браузер заблокировал открытие новой вкладки.");
                cameraTab.opener = null;
            }

            const {url} = await getClassroomCameraLink(classroomId, camera.id, selectedQuality, kind);
            if (cameraTab) {
                if (!/^https?:\/\//i.test(url)) throw new Error("Некорректный адрес веб-интерфейса камеры.");
                cameraTab.location.replace(url);
            } else {
                await copyText(url, document.body);
                notify("RTSP-ссылка скопирована.", "success");
            }
        } catch (error) {
            cameraTab?.close();
            notify(extractErrorDetail(error), "error");
        } finally {
            setOpeningCameraLink(false);
        }
    }

    function toggleMute() {
        const nextMuted = !isMuted;
        isMutedRef.current = nextMuted;
        setIsMuted(nextMuted);

        if (videoRef.current) {
            videoRef.current.muted = nextMuted;

            if (!nextMuted) {
                void videoRef.current.play().catch((err: unknown) => {
                    setError(
                        `Не удалось включить звук: ${extractErrorDetail(err)}`,
                    );
                });
            }
        }
    }

    function openFullscreen() {
        const video = videoRef.current;

        if (!video) {
            return;
        }

        const fullscreenResult = requestFullscreen(showPtz && stageRef.current ? stageRef.current : video, video);

        if (fullscreenResult instanceof Promise) {
            fullscreenResult.catch((err: unknown) => {
                setError(
                    `Не удалось открыть полноэкранный режим: ${extractErrorDetail(err)}`,
                );
            });
        }
    }

    return (
        <section className="classroom-camera-panel">
            <div className="classroom-camera-panel__header">
                <button
                    type="button"
                    className="classroom-camera-panel__summary"
                    aria-expanded={isOpen}
                    onClick={togglePanel}
                >
                    <span>{isOpen ? "▼" : "▶"}</span>
                    <span>Камера: {camera.name}</span>
                </button>
                {camera.onvif && canViewInformation && (
                    <button
                        type="button"
                        className="classroom-camera-panel__information"
                        title="Информация о камере"
                        aria-label={`Информация о камере ${camera.name}`}
                        onClick={() => setInformationOpen(true)}
                    >
                        <span aria-hidden="true">i</span>
                    </button>
                )}
                {isOpen && <span className="device-fps">({fps} FPS)</span>}
                {camera.onvif && canViewInformation && informationOpen && (
                    <CameraInformationDialog
                        classroomId={classroomId}
                        cameraId={camera.id}
                        name={camera.name}
                        onClose={() => setInformationOpen(false)}
                    />
                )}
            </div>

            {isOpen && (
                <div className="classroom-camera-panel__body">
                    {error && <pre className="classroom-camera-panel__error">{error}</pre>}
                    <div className="classroom-camera-panel__player">
                        <div className="classroom-camera-panel__stage" ref={stageRef} tabIndex={showPtz ? 0 : undefined}>
                            <video
                                ref={videoRef}
                                className="classroom-camera-panel__video"
                                muted={isMuted}
                                autoPlay
                                playsInline
                                disablePictureInPicture
                                onContextMenu={(event) => event.preventDefault()}
                            />
                            {playback.phase !== "playing" && (
                                <div className="classroom-camera-panel__status" role="status">
                                    {playback.error ?? "Подключение к камере…"}
                                </div>
                            )}
                            {showPtz && (
                                <CameraPtzControls
                                    key={selectedQuality}
                                    classroomId={classroomId}
                                    cameraId={camera.id}
                                    quality={selectedQuality}
                                    stageRef={stageRef}
                                />
                            )}
                        </div>
                        <div className="classroom-camera-panel__controls">
                            <div>
                                {hasQualityChoice ? (
                                    <label className="classroom-camera-panel__quality-select">
                                        <span>Качество</span>
                                        <select value={selectedQuality}
                                            onChange={(event) => handleQualityChange(event.target.value)}>
                                            {camera.qualities.map((quality) => (
                                                <option key={quality} value={quality}>
                                                    {cameraQualityLabel(quality, resolutions[quality], camera.qualities)}
                                                </option>
                                            ))}
                                        </select>
                                    </label>
                                ) : (
                                    <span className="classroom-camera-panel__quality-select">
                                        <span>Качество</span>
                                        <span className="classroom-camera-panel__quality-badge">
                                            {cameraQualityLabel(selectedQuality, resolutions[selectedQuality], camera.qualities)}
                                        </span>
                                    </span>
                                )}
                                {canViewInformation && (
                                    <>
                                        <button type="button" className="classroom-camera-panel__control-button classroom-camera-panel__link-button"
                                            title="Открыть веб-интерфейс камеры" aria-label="Открыть веб-интерфейс камеры"
                                            disabled={openingCameraLink} onClick={() => void handleCameraLink("web")}>
                                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
                                                <circle cx="12" cy="12" r="9" />
                                                <ellipse cx="12" cy="12" rx="4" ry="9" />
                                                <path d="M3 12h18M5 7.5h14M5 16.5h14" />
                                            </svg>
                                        </button>
                                        <button type="button" className="classroom-camera-panel__control-button classroom-camera-panel__link-button"
                                            title="Скопировать RTSP-ссылку выбранного потока" aria-label="Скопировать RTSP-ссылку выбранного потока"
                                            disabled={openingCameraLink} onClick={() => void handleCameraLink("rtsp")}>
                                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
                                                <rect x="8" y="8" width="12" height="12" rx="2" />
                                                <path d="M16 5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2" />
                                            </svg>
                                        </button>
                                    </>
                                )}
                            </div>

                            <div>
                                <button
                                    type="button"
                                    className="classroom-camera-panel__control-button"
                                    onClick={toggleMute}
                                >
                                    {isMuted ? "🔇" : "🔊"}
                                </button>
                                <button
                                    type="button"
                                    className="classroom-camera-panel__control-button"
                                    onClick={openFullscreen}
                                >
                                    ⛶
                                </button>
                            </div>
                        </div>
                    </div>
                </div>
            )}
        </section>
    );
}
