import { useState } from "react";
import { extractErrorDetail, runOverviewPower, type DeviceOverviewRow, type OverviewPowerAction, type VeyonDeviceAction } from "../../api";
import { ClassroomActionGroup, ClassroomActionTile } from "../../components/ClassroomActionGroup";
import { bulkNotification, useNotify } from "../../components/Notifications/notificationContext";
import { ActionDialog } from "../../components/Veyon/ActionDialog";
import { actionTitles, type ActionPayload } from "../../components/Veyon/actionTitles";
import { CommandOutputDialog } from "../../components/Veyon/CommandOutputDialog";
import { DemonstrationControls } from "../../components/Veyon/DemonstrationControls";

const titles = {
    wake: "Разбудить", "power-down": "Выключить", reboot: "Перезагрузить",
    "wan-block": "Отключить Интернет", "wan-allow": "Включить Интернет",
};

type Props = {selection: DeviceOverviewRow[]; canManageCommands: boolean; canDemonstrate: boolean};

export function OverviewActions({selection, canManageCommands, canDemonstrate}: Props) {
    const [busy, setBusy] = useState(false);
    const [dialog, setDialog] = useState<{action: VeyonDeviceAction; ids: number[]} | null>(null);
    const [output, setOutput] = useState<{classroomId: number; ids: number[]} | null>(null);
    const notify = useNotify();
    const ids = selection.map(row => row.id);
    const first = selection[0];
    const classroomId = first && selection.every(row => row.classroom_id === first.classroom_id) ? first.classroom_id : null;
    const disabled = busy || ids.length === 0;
    const selectionLabel = "Выбрано: " + ids.length;

    async function send(action: OverviewPowerAction, targets = ids) {
        if (busy || !targets.length) return;
        const title = typeof action === "string" ? titles[action] : actionTitles[action.action];
        setBusy(true);
        setDialog(null);
        try {
            const result = await runOverviewPower(action, targets);
            const status = bulkNotification("Все устройства", title, result);
            notify(status.content, status.kind);
        } catch (error) {
            notify({context: "Все устройства", action: title, items: [extractErrorDetail(error)]}, "error");
        } finally {
            setBusy(false);
        }
    }

    function open(action: VeyonDeviceAction) {
        if (!disabled) setDialog({action, ids});
    }

    function inputAction(action: VeyonDeviceAction, color: string, close: () => void) {
        return <button type="button" className={color} disabled={disabled} onClick={() => {
            close();
            open(action);
        }}>{actionTitles[action]}</button>;
    }

    function direct(action: OverviewPowerAction, color: string, close: () => void) {
        return <button type="button" className={color} disabled={disabled} onClick={() => {
            close();
            void send(action);
        }}>{typeof action === "string" ? titles[action] : actionTitles[action.action]}</button>;
    }

    function submit(payload: ActionPayload) {
        if (dialog) void send(payload, dialog.ids);
    }

    return <div className="classroom-action-tiles">
        <ClassroomActionGroup group="internet" classroomName={selectionLabel} disabled={disabled}>
            {close => <>
                {direct("wan-block", "danger-button", close)}
                {direct("wan-allow", "success-button", close)}
            </>}
        </ClassroomActionGroup>
        <ClassroomActionGroup group="power" classroomName={selectionLabel} disabled={disabled}>
            {close => <>
                {direct("wake", "success-button", close)}
                {direct("power-down", "danger-button", close)}
                {direct("reboot", "secondary-button", close)}
                {canManageCommands && direct({action: "install-updates-and-power-down"}, "danger-button", close)}
                {direct({action: "power-down-confirmed"}, "orange-button", close)}
                {inputAction("power-down-delayed", "purple-button", close)}
            </>}
        </ClassroomActionGroup>
        <ClassroomActionGroup group="authorization" classroomName={selectionLabel} disabled={disabled}>
            {close => <>
                {inputAction("login", "success-button", close)}
                {inputAction("logout", "danger-button", close)}
            </>}
        </ClassroomActionGroup>
        <ClassroomActionGroup group="attention" classroomName={selectionLabel} disabled={disabled}>
            {close => <>
                {direct({action: "screen-off"}, "danger-button", close)}
                {direct({action: "screen-on"}, "success-button", close)}
            </>}
        </ClassroomActionGroup>
        <ClassroomActionTile group="message" disabled={disabled} onClick={() => open("message")} />
        <ClassroomActionTile group="website" disabled={disabled} onClick={() => open("website")} />
        {canManageCommands && <ClassroomActionGroup group="commands" classroomName={selectionLabel} disabled={disabled}>
            {close => <>
                {inputAction("command", "danger-button", close)}
                <button type="button" className="danger-button" disabled={disabled || classroomId === null} onClick={() => {
                    if (classroomId !== null) {
                        close();
                        setOutput({classroomId, ids});
                    }
                }}>Команда с выводом</button>
                {classroomId === null && ids.length > 0 && <span className="muted">Для команды с выводом выберите устройства одной аудитории.</span>}
            </>}
        </ClassroomActionGroup>}
        {canDemonstrate && <ClassroomActionGroup group="demonstration" classroomName={selectionLabel} disabled={disabled}>
            {() => classroomId === null
                ? <span className="muted">Для демонстрации выберите устройства одной аудитории.</span>
                : <DemonstrationControls scope="classrooms" targetId={classroomId} classroomId={classroomId}
                    disabled={disabled} deviceIds={ids} />}
        </ClassroomActionGroup>}
        {dialog && <ActionDialog key={dialog.action} action={dialog.action}
            description={"Выбрано: " + dialog.ids.length} busy={busy} error={null}
            onClose={() => setDialog(null)} onSubmit={submit} />}
        {output && <CommandOutputDialog scope="classrooms" targetId={output.classroomId} deviceIds={output.ids}
            title="Выбранные устройства" onClose={() => setOutput(null)} />}
    </div>;
}
