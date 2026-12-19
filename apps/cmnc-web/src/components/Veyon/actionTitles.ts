import type { runVeyonAction, VeyonDeviceAction } from "../../api";

export const actionTitles: Record<VeyonDeviceAction, string> = {
    "install-updates-and-power-down": "Установить обновления и выключить",
    "power-down-confirmed": "Выключить после подтверждения", "power-down-delayed": "Выключить по истечению времени",
    login: "Залогиниться", logout: "Разлогиниться", "screen-off": "Погасить экран", "screen-on": "Разрешить экран",
    message: "Сообщение", website: "Открыть сайт", command: "Выполнить команду",
};
export type ActionPayload = Parameters<typeof runVeyonAction>[1];
