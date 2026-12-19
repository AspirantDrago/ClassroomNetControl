import { useRef } from "react";
import { DeviceThumbnail } from "./DeviceThumbnail";
import type { DashboardDevice } from "../../api";
import { getDeviceTitle } from "../../utils/devices";
import { formatUsername } from "../../utils/usernames";
import "./DeviceCard.css";

type DeviceCardProps = {
    device: DashboardDevice;
    busyDeviceId: number | null;
    onBlock: (deviceId: number) => Promise<void>;
    onAllow: (deviceId: number) => Promise<void>;
    onEdit: (device: DashboardDevice) => void;
    canControlWan: boolean;
    showThumbnails: boolean;
};

export function DeviceCard(props: DeviceCardProps) {
    const {
        device,
        busyDeviceId,
        onBlock,
        onAllow,
        onEdit,
        canControlWan,
        showThumbnails,
    } = props;
    const cardRef = useRef<HTMLDivElement>(null);
    const screenLocked = device.screen_mode === "screen-lock";
    const fullscreenDemo = device.screen_mode === "demo-fullscreen";
    const screenModeLabel = screenLocked ? "Экран заблокирован" : "Полноэкранная демонстрация";
    const busy = busyDeviceId === device.id;
    const username = !device.is_non_pc && device.online && device.current_user_known ? formatUsername(device.current_user) : "";

    return (
        <div ref={cardRef} className={`device-card ${device.online ? "device-online" : "device-offline"} ${device.is_non_pc ? "device-non-pc" : ""}`}
            onClick={(event) => {
                if (!(event.target as HTMLElement).closest("button")) onEdit(device);
            }}>
            <button type="button" className="device-open-button"
                aria-label={`Открыть устройство ${getDeviceTitle(device)}`}
                onClick={(event) => { event.stopPropagation(); onEdit(device); }} />
            <div className="device-card-content">
                {showThumbnails && !device.is_non_pc && (screenLocked || fullscreenDemo) && (
                    <div className="device-mode-preview device-thumbnail-preview" role="img"
                        aria-label={screenModeLabel} title={screenModeLabel}>
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75"
                            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            {screenLocked ? <>
                                <rect x="5" y="10" width="14" height="11" rx="2" />
                                <path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2" />
                            </> : <>
                                <rect x="3" y="4" width="18" height="13" rx="2" />
                                <path d="M8 21h8m-4-4v4M10 8l5 2.5-5 2.5z" />
                            </>}
                        </svg>
                    </div>
                )}
                {showThumbnails && !screenLocked && !fullscreenDemo && !device.is_non_pc && device.online && device.static_ip && <DeviceThumbnail
                    key={`${device.id}:${device.static_ip}`} deviceId={device.id} title={getDeviceTitle(device)} username={username} cardRef={cardRef} />}
                <div className="device-description">
                    <div className="device-card-header">
                        <div className="device-title">{getDeviceTitle(device)}</div>
                    </div>
                    <div className="device-info">
                        <div className="device-subtitle">{device.mac_address}</div>
                        <div className="device-subtitle">{device.static_ip ?? "-"}</div>
                        <div className="device-subtitle">{device.observed_hostname ?? device.hostname ?? "-"}</div>
                        {!device.is_non_pc && <div className="device-subtitle device-current-user" title={username || undefined}>{username || "—"}</div>}
                    </div>
                </div>
            </div>

            {device.sync_error && <div className="error-text">{device.sync_error}</div>}

            {!device.wan_protected && <div className="device-actions">
                {device.wan_allowed ? (
                    canControlWan ? (
                        <button
                            disabled={busy}
                            onClick={(event) => {
                                event.stopPropagation();
                                void onBlock(device.id);
                            }}
                        >
                            <InternetStatusPill device={device} />
                        </button>
                    ) : (
                        <InternetStatusPill device={device} />
                    )
                ) : canControlWan ? (
                    <button
                        disabled={busy}
                        onClick={(event) => {
                            event.stopPropagation();
                            void onAllow(device.id);
                        }}
                    >
                        <NoInternetStatusPill device={device} />
                    </button>
                ) : (
                    <NoInternetStatusPill device={device} />
                )}
            </div>}
        </div>
    );
}

function InternetStatusPill(props: { device: DashboardDevice }) {
    const { device } = props;

    return (
        <span
            className={`status-pill status-online ${
                device.sync_status === "pending" ? "status-pending" : ""
            }`}
        >
            Internet
        </span>
    );
}

function NoInternetStatusPill(props: { device: DashboardDevice }) {
    const { device } = props;

    return (
        <span
            className={`status-pill status-offline ${
                device.sync_status === "pending" ? "status-pending" : ""
            }`}
        >
            no Internet
        </span>
    );
}
