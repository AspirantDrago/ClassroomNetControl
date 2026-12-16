import Hls from "hls.js";
import { useEffect, useMemo, useRef, useState } from "react";

import {
    type CameraQuality,
    type CameraSessionResponse,
    type ClassroomCamera,
    createClassroomCameraSession,
    deleteCameraSession,
    extractErrorDetail,
    getCameraStreamUrl,
    getClassroomCameraResolutions,
    getClassroomCameraLink,
} from "../../api";
import { CameraInformationDialog } from "./CameraInformationDialog";
import { CameraPtzControls } from "./CameraPtzControls";
import { cameraQualityLabel } from "../../config/cameraQuality";
import { copyText } from "../../clipboard";
import { useNotify } from "../Notifications/notificationContext";
import "./ClassroomCameraPanel.css";

type ClassroomCameraPanelProps = {
    classroomId: number;
    camera: ClassroomCamera;
    canViewInformation?: boolean;
    canControlOnvif?: boolean;
};

const ACCESS_TOKEN_STORAGE_KEY = "cmnc_access_token";
const CAMERA_HLS_LATENCY = (() => {
    const defaults = {liveSyncDurationCount: 3, liveMaxLatencyDurationCount: 8};
    const liveSyncDurationCount = Number(
        import.meta.env.VITE_CAMERA_HLS_LIVE_SYNC_DURATION_COUNT?.trim() || defaults.liveSyncDurationCount,
    );
    const liveMaxLatencyDurationCount = Number(
        import.meta.env.VITE_CAMERA_HLS_LIVE_MAX_LATENCY_DURATION_COUNT?.trim() || defaults.liveMaxLatencyDurationCount,
    );

    if (!Number.isSafeInteger(liveSyncDurationCount) || liveSyncDurationCount < 1
        || !Number.isSafeInteger(liveMaxLatencyDurationCount) || liveMaxLatencyDurationCount <= liveSyncDurationCount) {
        console.warn("Некорректные параметры задержки HLS. Используются 3 и 8.");
        return defaults;
    }

    return {liveSyncDurationCount, liveMaxLatencyDurationCount};
})();

function getVideoErrorMessage(video: HTMLVideoElement): string {
    const mediaError = video.error;

    if (mediaError === null) {
        return "Ошибка воспроизведения видео.";
    }

    if (mediaError.code === MediaError.MEDIA_ERR_ABORTED) {
        return "Воспроизведение видео было прервано.";
    }

    if (mediaError.code === MediaError.MEDIA_ERR_NETWORK) {
        return "Сетевая ошибка при загрузке видео.";
    }

    if (mediaError.code === MediaError.MEDIA_ERR_DECODE) {
        return "Браузер не смог декодировать видеопоток. Проверьте, что backend отдаёт H.264/yuv420p и совместимый звук AAC или поток без звука.";
    }

    if (mediaError.code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) {
        return "Источник видео не поддерживается браузером. Проверьте HLS playlist/сегменты и codec string.";
    }

    return `Ошибка воспроизведения видео. Код: ${mediaError.code}.`;
}

function getAuthToken(): string | null {
    return window.localStorage.getItem(ACCESS_TOKEN_STORAGE_KEY);
}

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

    const [sessionVersion, setSessionVersion] = useState(0);
    const [isOpen, setIsOpen] = useState(false);
    const [informationOpen, setInformationOpen] = useState(false);
    const [fps, setFps] = useState(0);
    const [discoveredResolutions, setDiscoveredResolutions] = useState<Partial<Record<CameraQuality, string>>>({});
    const [playbackResolutions, setPlaybackResolutions] = useState<Partial<Record<CameraQuality, string>>>({});
    const [isMuted, setIsMuted] = useState(true);
    const [selectedQuality, setSelectedQuality] = useState<CameraQuality | null>(
        defaultQuality,
    );
    const [session, setSession] = useState<CameraSessionResponse | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [, setStatus] = useState<string | null>(null);

    useEffect(() => {
        isMutedRef.current = isMuted;

        if (videoRef.current) {
            videoRef.current.muted = isMuted;
        }
    }, [isMuted]);

    useEffect(() => {
        setSelectedQuality(defaultQuality);
    }, [defaultQuality]);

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

    useEffect(() => {
        let cancelled = false;
        let createdSessionId: string | null = null;

        async function openSession() {
            setFps(0);
            if (!isOpen || selectedQuality === null || camera.id === null) {
                setSession(null);
                setBusy(false);
                setStatus(null);
                return;
            }

            setBusy(true);
            setError(null);
            setStatus("Создание HLS-сессии...");
            setSession(null);

            try {
                const createdSession = await createClassroomCameraSession(
                    classroomId,
                    camera.id,
                    selectedQuality,
                );

                createdSessionId = createdSession.session_id;

                if (cancelled) {
                    await deleteCameraSession(createdSession.session_id);
                    return;
                }

                setSession(createdSession);
                setStatus("HLS-сессия создана. Загрузка playlist...");
            } catch (err) {
                if (!cancelled) {
                    setError(extractErrorDetail(err));
                    setStatus(null);
                }
            } finally {
                if (!cancelled) {
                    setBusy(false);
                }
            }
        }

        const pageHide = () => { if (createdSessionId) void deleteCameraSession(createdSessionId).catch(() => {}); };
        const pageShow = (event: PageTransitionEvent) => { if (event.persisted && isOpen) setSessionVersion(value => value + 1); };
        window.addEventListener("pagehide", pageHide);
        window.addEventListener("pageshow", pageShow);
        void openSession();

        return () => {
            window.removeEventListener("pagehide", pageHide);
            window.removeEventListener("pageshow", pageShow);
            cancelled = true;

            if (createdSessionId !== null) {
                void deleteCameraSession(createdSessionId).catch(() => {});
            }
        };
    }, [camera.id, classroomId, isOpen, selectedQuality, sessionVersion]);

    const streamUrl = session ? getCameraStreamUrl(session.url) : null;

    useEffect(() => {
        const video = videoRef.current;

        if (!video || !streamUrl) {
            return undefined;
        }

        setError(null);
        setStatus("Инициализация HLS-плеера...");

        video.muted = isMutedRef.current;
        video.autoplay = true;
        video.playsInline = true;
        video.pause();
        video.removeAttribute("src");
        video.load();

        let hls: Hls | null = null;
        let stopped = false;
        let recoverMediaErrorCount = 0;
        let lastPlaybackTime = 0;
        let lastProgressAt = performance.now();
        const playbackWatchdog = setInterval(() => {
            if (stopped || document.hidden) { lastProgressAt = performance.now(); return; }
            if (Math.abs(video.currentTime - lastPlaybackTime) > 0.1) {
                lastPlaybackTime = video.currentTime;
                lastProgressAt = performance.now();
            } else if (performance.now() - lastProgressAt > 30_000) {
                lastProgressAt = performance.now();
                setSessionVersion(value => value + 1);
            }
        }, 5000);

        const handleVideoError = () => {
            if (!stopped) {
                setError(getVideoErrorMessage(video));
            }
        };

        video.addEventListener("error", handleVideoError);

        const tryPlay = () => {
            if (stopped) {
                return;
            }

            const playPromise = video.play();

            if (playPromise !== undefined) {
                playPromise.catch((err: unknown) => {
                    if (!stopped) {
                        setError(
                            `Не удалось запустить видео в браузере: ${extractErrorDetail(err)}`,
                        );
                    }
                });
            }
        };

        // Chrome/Edge/Firefox должны идти через hls.js. Нативный HLS оставляем только
        // как fallback для Safari, где MediaSource/Hls может быть недоступен.
        if (Hls.isSupported()) {
            hls = new Hls({
                enableWorker: true,
                lowLatencyMode: false,
                ...CAMERA_HLS_LATENCY,
                manifestLoadingMaxRetry: 8,
                manifestLoadingRetryDelay: 1000,
                levelLoadingMaxRetry: 8,
                levelLoadingRetryDelay: 1000,
                fragLoadingMaxRetry: 8,
                fragLoadingRetryDelay: 1000,
                backBufferLength: 30,
                xhrSetup: (xhr) => {
                    const token = getAuthToken();

                    if (token) {
                        xhr.setRequestHeader("Authorization", `Bearer ${token}`);
                    }
                },
            });

            hls.on(Hls.Events.MEDIA_ATTACHED, () => {
                if (stopped) {
                    return;
                }

                setStatus("MediaSource подключён. Загрузка playlist...");
                hls?.loadSource(streamUrl);
            });

            hls.on(Hls.Events.MANIFEST_PARSED, (_event, data) => {
                setStatus(`Playlist загружен. Уровней качества: ${data.levels.length}. Запуск видео...`);
                tryPlay();
            });

            hls.on(Hls.Events.LEVEL_LOADED, () => {
                setStatus("HLS playlist загружен. Ожидание сегментов...");
                tryPlay();
            });

            hls.on(Hls.Events.FRAG_LOADED, () => {
                setStatus("HLS-сегмент загружен. Запуск видео...");
                tryPlay();
            });

            hls.on(Hls.Events.FRAG_BUFFERED, () => {
                setStatus(null);
                tryPlay();
            });

            hls.on(Hls.Events.ERROR, (_event, data) => {
                const message = `HLS error: type=${data.type}; details=${data.details}; fatal=${String(data.fatal)}`;

                if (!data.fatal) {
                    setStatus(message);
                    return;
                }

                setError(message);

                if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
                    hls?.startLoad();
                    return;
                }

                if (data.type === Hls.ErrorTypes.MEDIA_ERROR && recoverMediaErrorCount < 3) {
                    recoverMediaErrorCount += 1;
                    hls?.recoverMediaError();
                    return;
                }

                hls?.destroy();
                hls = null;
            });

            hls.attachMedia(video);

            return () => {
                stopped = true;
                clearInterval(playbackWatchdog);
                video.removeEventListener("error", handleVideoError);
                hls?.destroy();
                video.pause();
                video.removeAttribute("src");
                video.load();
            };
        }

        if (video.canPlayType("application/vnd.apple.mpegurl")) {
            setStatus("Используется нативный HLS-плеер браузера...");
            video.src = streamUrl;
            video.addEventListener("loadedmetadata", tryPlay);
            video.addEventListener("canplay", tryPlay);
            video.load();
            tryPlay();

            return () => {
                stopped = true;
                clearInterval(playbackWatchdog);
                video.removeEventListener("error", handleVideoError);
                video.removeEventListener("loadedmetadata", tryPlay);
                video.removeEventListener("canplay", tryPlay);
                video.pause();
                video.removeAttribute("src");
                video.load();
            };
        }

        setError("HLS не поддерживается этим браузером.");

        return () => {
            stopped = true;
            clearInterval(playbackWatchdog);
            video.removeEventListener("error", handleVideoError);
        };
    }, [streamUrl]);

    const sessionQuality = session?.quality;
    useEffect(() => {
        const video = videoRef.current;
        if (!isOpen || !streamUrl || !video || !sessionQuality) {
            return;
        }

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
            video.removeEventListener("resize", updateResolution);
            video.removeEventListener("loadeddata", updateResolution);
            video.removeEventListener("playing", updateResolution);
        };
    }, [isOpen, streamUrl, sessionQuality]);

    if (!camera.enabled || camera.id === null || selectedQuality === null) {
        return null;
    }

    const hasQualityChoice = camera.qualities.length > 1;
    const resolutions = {...playbackResolutions, ...discoveredResolutions, ...camera.quality_resolutions};

    function togglePanel() {
        setError(null);
        setStatus(null);
        setIsOpen((value) => !value);
    }

    function handleQualityChange(value: string) {
        const quality = camera.qualities.find((quality) => quality === value);
        if (!quality) return;
        setError(null);
        setStatus(null);
        setSelectedQuality(quality);
    }

    async function useCameraLink(kind: "web" | "rtsp") {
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
                    {streamUrl ? (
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
                                {showPtz && session && (
                                    <CameraPtzControls
                                        key={session.quality}
                                        classroomId={classroomId}
                                        cameraId={camera.id}
                                        quality={session.quality}
                                        stageRef={stageRef}
                                    />
                                )}
                            </div>
                            <div className="classroom-camera-panel__controls">
                                <div>
                                    {hasQualityChoice ? (
                                        <label className="classroom-camera-panel__quality-select">
                                            <span>Качество</span>
                                            <select value={selectedQuality} disabled={busy}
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
                                                disabled={openingCameraLink} onClick={() => void useCameraLink("web")}>
                                                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
                                                    <circle cx="12" cy="12" r="9" />
                                                    <ellipse cx="12" cy="12" rx="4" ry="9" />
                                                    <path d="M3 12h18M5 7.5h14M5 16.5h14" />
                                                </svg>
                                            </button>
                                            <button type="button" className="classroom-camera-panel__control-button classroom-camera-panel__link-button"
                                                title="Скопировать RTSP-ссылку выбранного потока" aria-label="Скопировать RTSP-ссылку выбранного потока"
                                                disabled={openingCameraLink} onClick={() => void useCameraLink("rtsp")}>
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
                    ) : (
                        <div className="classroom-camera-panel__placeholder">
                            {busy
                                ? `Подключение: ${cameraQualityLabel(selectedQuality)}...`
                                : "Видео недоступно."}
                        </div>
                    )}
                </div>
            )}
        </section>
    );
}
