import { useId, type ReactNode } from "react";

const groups = {
    internet: { label: "Интернет", color: "#60a5fa", icon: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18" /><ellipse cx="12" cy="12" rx="4" ry="9" /></> },
    power: { label: "Питание", color: "#f87171", icon: <path d="M12 3v8m5.65-4.65a8 8 0 1 1-11.3 0" /> },
    authorization: {
        label: "Вход",
        dialogTitle: "Вход в учётную запись Windows",
        color: "#e5e7eb",
        icon: <>
            <circle cx="8.5" cy="6" r="3.25" />
            <path d="M12 13a8.6 8.6 0 0 0-3.5-.75c-3.9 0-6.5 2.5-6.5 6V20h4.5" />
            <path stroke="#fb923c" d="M14.7 13.7a4 4 0 1 1 2.6 2.6L15 18.6h-1.6v1.6L12 21.6H9.4V19zM18.5 11h.01" />
        </>,
    },
    attention: {
        label: "Экран",
        dialogTitle: "Блокировка экрана",
        color: "#facc15",
        icon: <>
            <path d="M20 8V5a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h8m-2 0v4m-4 0h8" />
            <rect x="14" y="13" width="8" height="7" rx="1.5" />
            <path d="M16 13v-2a2 2 0 0 1 4 0v2m-2 3v1" />
        </>,
    },
    message: { label: "Сообщение", color: "#4ade80", icon: <path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-5 3v-3H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm2 5h10M7 13h7" /> },
    website: { label: "Сайт", color: "#60a5fa", icon: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M3 9h18m-12 6h6m-2-2 2 2-2 2" /></> },
    commands: { label: "Команды", color: "#c4b5fd", icon: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="m7 9 3 3-3 3m6 0h4" /></> },
    demonstration: { label: "Демонстрация", color: "#22d3ee", icon: <><rect x="3" y="4" width="18" height="13" rx="2" /><path d="M8 21h8m-4-4v4m-2-13 5 2.5L10 13z" /></> },
};

export function ClassroomActionTile({ group, disabled, onClick }: {
    group: keyof typeof groups;
    disabled?: boolean;
    onClick: () => void;
}) {
    const { label, color, icon } = groups[group];
    return <button type="button" className="classroom-action-tile" disabled={disabled}
        aria-haspopup="dialog" onClick={onClick}>
        <svg viewBox="0 0 24 24" stroke={color} aria-hidden="true">{icon}</svg>
        {label}
    </button>;
}

export function ClassroomActionGroup({ group, classroomName, disabled, footer, children }: {
    group: keyof typeof groups;
    classroomName: string;
    disabled?: boolean;
    footer?: ReactNode;
    children: (close: () => void) => ReactNode;
}) {
    const dialogId = useId();
    const titleId = useId();
    const definition = groups[group];
    const title = "dialogTitle" in definition ? definition.dialogTitle : definition.label;
    function getDialog() {
        const element = document.getElementById(dialogId);
        return element instanceof HTMLDialogElement ? element : null;
    }
    const close = () => getDialog()?.close();

    return <>
        <ClassroomActionTile group={group} disabled={disabled} onClick={() => getDialog()?.showModal()} />
        <dialog id={dialogId} className="modal-card classroom-action-dialog" aria-labelledby={titleId}>
            <div className="modal-header">
                <div>
                    <h3 id={titleId}>{title}</h3>
                    <div className="muted">{classroomName}</div>
                </div>
                <button className="modal-close-button" type="button" aria-label="Закрыть" onClick={close}>×</button>
            </div>
            <div className="classroom-actions">{children(close)}</div>
            {footer}
        </dialog>
    </>;
}
