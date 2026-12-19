import { useEffect, useState, type RefObject } from "react";

import {
    type CameraQuality,
    createClassroomCameraSession,
    deleteCameraSession,
    extractErrorDetail,
    renewCameraSession,
    sendCameraOffer,
} from "../../api";

type Playback = {phase: "connecting" | "playing" | "retrying"; error?: string};

function waitForIce(peer: RTCPeerConnection, signal: AbortSignal): Promise<void> {
    return new Promise((resolve) => {
        if (peer.iceGatheringState === "complete" || signal.aborted) {
            resolve();
            return;
        }
        const finish = () => {
            window.clearTimeout(timer);
            peer.removeEventListener("icegatheringstatechange", check);
            signal.removeEventListener("abort", finish);
            resolve();
        };
        const check = () => {
            if (peer.iceGatheringState === "complete") finish();
        };
        const timer = window.setTimeout(finish, 2000);
        peer.addEventListener("icegatheringstatechange", check);
        signal.addEventListener("abort", finish, {once: true});
    });
}

export function useCameraWebRtc(
    videoRef: RefObject<HTMLVideoElement | null>,
    classroomId: number,
    cameraId: number | null,
    quality: CameraQuality | null,
    isOpen: boolean,
): Playback {
    const [playback, setPlayback] = useState<Playback>({phase: "connecting"});
    const webRtcSupported = typeof RTCPeerConnection !== "undefined";

    useEffect(() => {
        const video = videoRef.current;
        if (!isOpen || !video || cameraId === null || quality === null || !webRtcSupported) return;

        let attempt: AbortController | undefined;
        let release: (() => void) | undefined;
        let retryTimer: number;
        let retryDelay = 1000;
        let suspended = false;

        function stop() {
            window.clearTimeout(retryTimer);
            attempt?.abort();
            release?.();
            release = undefined;
        }

        async function connect(video: HTMLVideoElement, camera: number, streamQuality: CameraQuality) {
            const controller = new AbortController();
            attempt = controller;
            const {signal} = controller;
            let sessionId: string | undefined;
            let peer: RTCPeerConnection | undefined;
            let watchdog: number | undefined;
            let heartbeat: number | undefined;
            let lastProgressAt = performance.now();
            let lastFrame = 0;
            setPlayback({phase: "connecting"});

            const onPlaying = () => {
                lastProgressAt = performance.now();
                retryDelay = 1000;
                setPlayback({phase: "playing"});
            };
            const onError = () => reconnect("Браузер не смог воспроизвести поток камеры.");
            release = () => {
                window.clearInterval(watchdog);
                window.clearTimeout(heartbeat);
                video.removeEventListener("playing", onPlaying);
                video.removeEventListener("error", onError);
                peer?.close();
                video.srcObject = null;
                if (sessionId) void deleteCameraSession(classroomId, sessionId).catch(() => {});
            };

            function reconnect(message: string) {
                if (signal.aborted || suspended) return;
                stop();
                setPlayback({phase: "retrying", error: message});
                retryTimer = window.setTimeout(() => void connect(video, camera, streamQuality), retryDelay);
                retryDelay = Math.min(retryDelay * 2, 15000);
            }

            try {
                const session = await createClassroomCameraSession(classroomId, camera, streamQuality);
                if (signal.aborted) {
                    void deleteCameraSession(classroomId, session.session_id).catch(() => {});
                    return;
                }
                sessionId = session.session_id;

                peer = new RTCPeerConnection({bundlePolicy: "max-bundle"});
                const connection = peer;
                const media = new MediaStream();
                connection.addTransceiver("video", {direction: "recvonly"});
                connection.addTransceiver("audio", {direction: "recvonly"});
                connection.addEventListener("track", ({track}) => {
                    if (signal.aborted) return;
                    media.addTrack(track);
                    if (video.srcObject !== media) video.srcObject = media;
                    if (track.kind === "video") void video.play().catch(() => {});
                });
                connection.addEventListener("connectionstatechange", () => {
                    if (connection.connectionState === "failed" || connection.connectionState === "closed") {
                        reconnect("Соединение с камерой потеряно.");
                    }
                });
                video.addEventListener("playing", onPlaying);
                video.addEventListener("error", onError);

                await connection.setLocalDescription(await connection.createOffer());
                await waitForIce(connection, signal);
                if (signal.aborted) return;
                const sdp = connection.localDescription?.sdp;
                if (!sdp) throw new Error("Браузер не создал предложение WebRTC.");
                const answer = await sendCameraOffer(
                    classroomId, sessionId, sdp, AbortSignal.any([signal, AbortSignal.timeout(45000)]),
                );
                if (signal.aborted) return;
                await connection.setRemoteDescription({type: "answer", sdp: answer.sdp});
                if (signal.aborted) return;

                const interval = Math.min(20, Math.floor(session.expires_in_seconds / 3)) * 1000;
                const renew = async () => {
                    try {
                        await renewCameraSession(
                            classroomId, session.session_id, AbortSignal.any([signal, AbortSignal.timeout(10000)]),
                        );
                        if (!signal.aborted) heartbeat = window.setTimeout(() => void renew(), interval);
                    } catch (error) {
                        reconnect(extractErrorDetail(error));
                    }
                };
                heartbeat = window.setTimeout(() => void renew(), interval);

                lastProgressAt = performance.now();
                watchdog = window.setInterval(() => {
                    const now = performance.now();
                    const frame = video.getVideoPlaybackQuality?.().totalVideoFrames ?? video.currentTime;
                    if (document.hidden || frame !== lastFrame) {
                        lastFrame = frame;
                        lastProgressAt = now;
                    } else if (now - lastProgressAt >= 15000) {
                        reconnect("Камера перестала передавать видео.");
                    }
                }, 1000);
            } catch (error) {
                reconnect(extractErrorDetail(error));
            }
        }

        const pageHide = () => {
            suspended = true;
            stop();
        };
        const pageShow = (event: PageTransitionEvent) => {
            if (event.persisted && suspended) {
                suspended = false;
                void connect(video, cameraId, quality);
            }
        };
        window.addEventListener("pagehide", pageHide);
        window.addEventListener("pageshow", pageShow);
        void connect(video, cameraId, quality);
        return () => {
            stop();
            window.removeEventListener("pagehide", pageHide);
            window.removeEventListener("pageshow", pageShow);
        };
    }, [cameraId, classroomId, isOpen, quality, videoRef, webRtcSupported]);

    return isOpen && !webRtcSupported
        ? {phase: "retrying", error: "Этот браузер не поддерживает WebRTC."}
        : playback;
}
