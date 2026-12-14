import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import {
    extractErrorDetail,
    getCameraControls,
    sendCameraControl,
    type CameraControlAction,
    type CameraControls,
    type CameraQuality,
} from "../../api";

type Props = {
    classroomId: number;
    cameraId: number;
    quality: CameraQuality;
    stageRef: RefObject<HTMLDivElement | null>;
};

const keyboard: Record<string, CameraControlAction | undefined> = {
    ArrowUp: "up",
    ArrowDown: "down",
    ArrowLeft: "left",
    ArrowRight: "right",
    " ": "home",
};

const iconPaths = {
    up: "M12 19V5m-6 6 6-6 6 6",
    down: "M12 5v14m-6-6 6 6 6-6",
    left: "M19 12H5m6-6-6 6 6 6",
    right: "M5 12h14m-6-6 6 6-6 6",
    home: "m3 11 9-7 9 7M6 9v11h12V9M10 20v-6h4v6",
    zoom_out: "M11 18a7 7 0 1 1 0-14 7 7 0 0 1 0 14Zm5-2 5 5M8 11h6",
    zoom_in: "M11 18a7 7 0 1 1 0-14 7 7 0 0 1 0 14Zm5-2 5 5M8 11h6m-3-3v6",
    light: "M10 17v-2a5 5 0 1 1 4 0v2m-4 3h4m-5-3h6M3 9h2m14 0h2M5 3l2 2m10 0 2-2",
};

function Icon({name}: {name: keyof typeof iconPaths}) {
    return <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor"
        strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d={iconPaths[name]}/>
    </svg>;
}

export function CameraPtzControls({classroomId, cameraId, quality, stageRef}: Props) {
    const [capabilities, setCapabilities] = useState<CameraControls | null>(null);
    const [message, setMessage] = useState<string | null>(null);
    const pending = useRef(false);
    const homeTimer = useRef<number | null>(null);
    const lastWheelAt = useRef(-Infinity);
    const homeHeld = useRef(false);
    const mounted = useRef(false);

    function clearHomeTimer() {
        if (homeTimer.current !== null) {
            window.clearTimeout(homeTimer.current);
            homeTimer.current = null;
        }
    }

    useEffect(() => {
        mounted.current = true;
        const controller = new AbortController();
        void getCameraControls(classroomId, cameraId, quality, controller.signal)
            .then((result) => {
                if (!controller.signal.aborted) setCapabilities(result);
            })
            .catch((error: unknown) => {
                if (!controller.signal.aborted) setMessage(extractErrorDetail(error));
            });

        return () => {
            mounted.current = false;
            controller.abort();
            clearHomeTimer();
        };
    }, [classroomId, cameraId, quality]);

    const send = useCallback(async (action: CameraControlAction, lightOn?: boolean) => {
        if (pending.current) return;
        pending.current = true;
        setMessage(null);
        try {
            const result = await sendCameraControl(classroomId, cameraId, quality, action, lightOn);
            if (mounted.current) {
                setCapabilities(result);
                if (action === "save_home") setMessage("Домашняя позиция сохранена");
            }
        } catch (error) {
            if (mounted.current) setMessage(extractErrorDetail(error));
        } finally {
            pending.current = false;
        }
    }, [classroomId, cameraId, quality]);

    const canPan = Boolean(capabilities?.pan_tilt);
    const canHome = Boolean(capabilities?.home);
    const canZoom = Boolean(capabilities?.zoom);

    useEffect(() => {
        const stage = stageRef.current;
        if (!stage) return;

        function onKeyDown(event: KeyboardEvent) {
            const action = keyboard[event.key];
            const target = event.target;
            if (!action || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey
                || (target instanceof HTMLElement && (target.isContentEditable || target.closest("input, textarea, select, dialog")))
                || document.querySelector("dialog[open]")) return;
            if (action === "home" && target instanceof HTMLElement && target.closest("button")) return;
            const activeStage = document.querySelector(".classroom-camera-panel__stage:hover")
                ?? document.activeElement?.closest(".classroom-camera-panel__stage");
            if (activeStage !== stage || !(action === "home" ? canHome : canPan)) return;
            event.preventDefault();
            if (action !== "home" || !event.repeat) void send(action);
        }

        function onWheel(event: WheelEvent) {
            if (!canZoom || !event.ctrlKey || !event.deltaY) return;
            event.preventDefault();
            const now = performance.now();
            if (now - lastWheelAt.current < 160) return;
            lastWheelAt.current = now;
            void send(event.deltaY < 0 ? "zoom_in" : "zoom_out");
        }

        window.addEventListener("keydown", onKeyDown);
        stage.addEventListener("wheel", onWheel, {passive: false});
        return () => {
            window.removeEventListener("keydown", onKeyDown);
            stage.removeEventListener("wheel", onWheel);
        };
    }, [canHome, canPan, canZoom, send, stageRef]);

    const directions = [
        ["up", "Вверх (↑)"], ["down", "Вниз (↓)"], ["left", "Влево (←)"], ["right", "Вправо (→)"],
    ] as const;
    const zoomActions = [["zoom_out", "Уменьшить (Ctrl + колесо вниз)"], ["zoom_in", "Увеличить (Ctrl + колесо вверх)"]] as const;
    const lightLabel = capabilities?.light_on ? "Выключить ИК-подсветку" : "Включить ИК-подсветку";

    return (
        <div className="classroom-camera-ptz">
            {(canPan || canHome || canZoom || capabilities?.light) && (
                <div className="classroom-camera-ptz__grid" role="group" aria-label="Управление камерой">
                    {canPan && directions.map(([action, label]) => (
                        <button key={action} type="button" className={`classroom-camera-ptz__${action}`}
                            aria-label={label} title={label} onClick={() => void send(action)}>
                            <Icon name={action}/>
                        </button>
                    ))}
                    {canHome && (
                        <button type="button" className="classroom-camera-ptz__home"
                            aria-label="Домашняя позиция (Пробел)"
                            title={capabilities?.save_home ? "Домой (Пробел). Удерживайте, чтобы запомнить позицию" : "Домой (Пробел)"}
                            onPointerDown={(event) => {
                                if (event.button !== 0) return;
                                clearHomeTimer();
                                homeHeld.current = false;
                                if (!capabilities?.save_home) return;
                                event.currentTarget.setPointerCapture(event.pointerId);
                                homeTimer.current = window.setTimeout(() => {
                                    homeTimer.current = null;
                                    homeHeld.current = true;
                                    void send("save_home");
                                }, 650);
                            }}
                            onPointerUp={clearHomeTimer}
                            onPointerCancel={clearHomeTimer}
                            onLostPointerCapture={clearHomeTimer}
                            onContextMenu={(event) => event.preventDefault()}
                            onClick={() => {
                                if (!homeHeld.current) void send("home");
                                homeHeld.current = false;
                            }}>
                            <Icon name="home"/>
                        </button>
                    )}
                    {canZoom && zoomActions.map(([action, label]) => (
                        <button key={action} type="button" className={`classroom-camera-ptz__${action}`}
                            aria-label={label} title={label} onClick={() => void send(action)}>
                            <Icon name={action}/>
                        </button>
                    ))}
                    {capabilities?.light && (
                        <button type="button" className="classroom-camera-ptz__light"
                            aria-label={lightLabel} title={lightLabel} aria-pressed={capabilities.light_on ?? undefined}
                            onClick={() => void send("light", !capabilities.light_on)}>
                            <Icon name="light"/>
                        </button>
                    )}
                </div>
            )}
            {message && <p className="classroom-camera-ptz__message" role="status">{message}</p>}
        </div>
    );
}
