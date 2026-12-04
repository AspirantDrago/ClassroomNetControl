import { Notifications } from "./components/Notifications/Notifications";
import React from "react";
import ReactDOM from "react-dom/client";
import "./styles/global.css";
import { App } from "./App";
import { onAuthenticationRequired } from "./api";
import { DeviceScreen } from "./components/Veyon/DeviceScreen";

const screenParameter = new URLSearchParams(window.location.search).get("veyon_device");
const screenDeviceId = screenParameter && /^\d+$/.test(screenParameter) ? Number(screenParameter) : 0;
const standaloneScreen = Number.isSafeInteger(screenDeviceId) && screenDeviceId > 0;
if (standaloneScreen) {
    document.title = new URLSearchParams(window.location.search).get("veyon_control") === "1" ? "Управление устройством" : "Экран устройства";
    onAuthenticationRequired(() => window.location.replace(window.location.pathname));
}

ReactDOM.createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
        <Notifications>
        {standaloneScreen ? <main className="veyon-screen-window"><DeviceScreen deviceId={screenDeviceId} deviceName={new URLSearchParams(window.location.search).get("veyon_device_name") ?? undefined} classroomName={new URLSearchParams(window.location.search).get("veyon_classroom_name") ?? undefined} control={new URLSearchParams(window.location.search).get("veyon_control") === "1"} standalone /></main> : <App />}
        </Notifications>
    </React.StrictMode>,
);
