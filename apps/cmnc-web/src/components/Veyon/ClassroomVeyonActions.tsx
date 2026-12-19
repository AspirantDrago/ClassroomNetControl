import { ClassroomActionGroup, ClassroomActionTile } from "../ClassroomActionGroup";
import { DemonstrationControls } from "./DemonstrationControls";
import { CommandOutputDialog } from "./CommandOutputDialog";
import { useNotify, bulkNotification } from "../Notifications/notificationContext";
import { useState, type ReactNode } from "react";
import { extractErrorDetail, runVeyonClassroomAction, type VeyonDeviceAction } from "../../api";
import { ActionDialog } from "./ActionDialog";
import { actionTitles, type ActionPayload } from "./actionTitles";

const titles: Record<VeyonDeviceAction, string> = {
    ...actionTitles,
    "power-down-confirmed": "Выключить все после подтверждения",
    "power-down-delayed": "Выключить все по истечению времени",
    login: "Залогиниться всем", logout: "Разлогиниться всем",
    "screen-off": "Погасить все экраны", "screen-on": "Разрешить все экраны",
    message: "Сообщение всем", website: "Открыть сайт всем", command: "Выполнить команду всем",
};

export function ClassroomVeyonActions({classroomId, classroomName, targetCount, lockedCount, ignoredCount, showPowerRow, veyonConfigured, role, disabled, onBusyChange, children}: {
    classroomId: number; classroomName: string; targetCount: number; lockedCount: number; ignoredCount: number; showPowerRow: boolean; veyonConfigured: boolean;
    role?: string; disabled: boolean; onBusyChange: (busy: boolean) => void; children: (close: () => void) => ReactNode;
}) {
    const [outputDialog, setOutputDialog] = useState(false);
    const [dialog, setDialog] = useState<VeyonDeviceAction | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const notify = useNotify();
    const admin = role === "admin" || role === "superadmin";
    const description = `Аудитория «${classroomName}»: устройств ${targetCount}. Устройства с защитой от массового управления через Veyon будут пропущены.`;

    async function send(payload: ActionPayload) {
        if (busy || disabled) return;
        setBusy(true); onBusyChange(true); setError(null);
        setDialog(null);

        try {
            const result = await runVeyonClassroomAction(classroomId, payload);
            if (result.queued_count !== undefined) {
                const items = [`Устройств в очереди: ${result.queued_count}`];
                if (result.failed_count) items.push(`С ошибкой: ${result.failed_count}`);
                if (result.skipped_count) items.push(`Пропущено: ${result.skipped_count}`);
                notify({context: classroomName, action: titles[payload.action], items},
                    result.failed_count ? (result.queued_count ? "warning" : "error") : "success");
                return;
            }
            const notification = bulkNotification(classroomName, titles[payload.action], result);
            notify(notification.content, notification.kind);
        } catch (err) { notify({context: classroomName, action: titles[payload.action], items: [extractErrorDetail(err)]}, "error"); }
        finally {setBusy(false); onBusyChange(false);}
    }
    function button(close: () => void, action: VeyonDeviceAction, color: string, input = false) {
        return <button type="button" className={color} disabled={busy || disabled} onClick={() => {
            setError(null);
            if (!input && !window.confirm(`${titles[action]}? ${description}`)) return;
            close();
            if (input) setDialog(action);
            else void send({action});
        }}>{titles[action]}</button>;
    }
    return <>
        {showPowerRow && <ClassroomActionGroup group="power" classroomName={classroomName}>
            {close => <>
                {children(close)}
                {veyonConfigured && targetCount > 0 && <>
                    {button(close, "power-down-confirmed", "orange-button")}
                    {button(close, "power-down-delayed", "purple-button", true)}
                </>}
            </>}
        </ClassroomActionGroup>}
        {veyonConfigured && targetCount > 0 && <>
            <ClassroomActionGroup group="authorization" classroomName={classroomName}>
                {close => <>{button(close, "login", "success-button", true)}{button(close, "logout", "danger-button", true)}</>}
            </ClassroomActionGroup>
            <ClassroomActionGroup group="attention" classroomName={classroomName}
                footer={<div className="classroom-attention-count muted">
                    <div>Устройств для применения: {targetCount}</div>
                    {ignoredCount > 0 && <div>Будет пропущено: {ignoredCount}</div>}
                </div>}>
                {close => <div className="classroom-attention-buttons">
                    {(["screen-off", "screen-on"] as const)
                        .filter(action => action === "screen-off" ? lockedCount < targetCount : lockedCount > 0)
                        .map(action => (
                        <button key={action} type="button" className={action === "screen-off" ? "danger-button" : "success-button"}
                            disabled={busy || disabled} onClick={() => { close(); void send({action}); }}>
                            <svg viewBox="0 0 24 24" aria-hidden="true">
                                <rect x="4" y="11" width="16" height="10" rx="2" />
                                <path d={action === "screen-off" ? "M7 11V7a5 5 0 0 1 10 0v4" : "M7 11V7a5 5 0 0 1 10 0"} />
                                <path d="M12 15v2" />
                            </svg>
                            <span>{titles[action]}</span>
                        </button>
                    ))}
                </div>}
            </ClassroomActionGroup>
            <ClassroomActionTile group="message" disabled={busy || disabled} onClick={() => setDialog("message")} />
            <ClassroomActionTile group="website" disabled={busy || disabled} onClick={() => setDialog("website")} />
            {admin && <ClassroomActionGroup group="commands" classroomName={classroomName}>
                {close => <>
                    {button(close, "command", "danger-button", true)}
                    <button type="button" className="danger-button" disabled={busy || disabled}
                        onClick={() => { close(); setOutputDialog(true); }}>Команда с выводом всем</button>
                </>}
            </ClassroomActionGroup>}
            {role === "superadmin" && <ClassroomActionGroup group="demonstration" classroomName={classroomName}>
                {() => <DemonstrationControls scope="classrooms" targetId={classroomId} classroomId={classroomId} disabled={busy || disabled} />}
            </ClassroomActionGroup>}
        </>}
        {veyonConfigured && outputDialog && <CommandOutputDialog scope="classrooms" targetId={classroomId} title={classroomName} onClose={() => setOutputDialog(false)}/>}
        {error && !dialog && <div className="device-modal-error" role="alert">{error}</div>}
        {dialog && <ActionDialog key={dialog} action={dialog} title={titles[dialog]} description={description} busy={busy} error={error}
            onClose={() => setDialog(null)} onSubmit={payload => void send(payload)}/>}
    </>;
}
