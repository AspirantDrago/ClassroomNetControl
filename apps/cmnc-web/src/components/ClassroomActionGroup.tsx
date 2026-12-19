import { useId, useRef, type ReactNode } from "react";

const groups = {
    internet: { label: "Интернет", color: "#60a5fa", icon: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18" /><ellipse cx="12" cy="12" rx="4" ry="9" /></> },
    power: { label: "Питание", color: "#f87171", icon: <path d="M12 3v8m5.65-4.65a8 8 0 1 1-11.3 0" /> },
    authorization: { label: "Авторизация", color: "#4ade80", icon: <><rect x="5" y="10" width="14" height="11" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2" /></> },
    attention: { label: "Внимание", color: "#facc15", icon: <path d="M5 19h14M4 16h16l-2-3V9a6 6 0 0 0-12 0v4zM10 21a2 2 0 0 0 4 0" /> },
    message: { label: "Сообщение всем", color: "#4ade80", icon: <path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-5 3v-3H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm2 5h10M7 13h7" /> },
    website: { label: "Открыть сайт всем", color: "#60a5fa", icon: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M3 9h18m-12 6h6m-2-2 2 2-2 2" /></> },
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

export function ClassroomActionGroup({ group, classroomName, disabled, children }: {
    group: keyof typeof groups;
    classroomName: string;
    disabled?: boolean;
    children: (close: () => void) => ReactNode;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    const titleId = useId();
    const { label } = groups[group];
    const close = () => dialog.current?.close();

    return <>
        <ClassroomActionTile group={group} disabled={disabled} onClick={() => dialog.current?.showModal()} />
        <dialog ref={dialog} className="modal-card classroom-action-dialog" aria-labelledby={titleId}>
            <div className="modal-header">
                <div>
                    <h3 id={titleId}>{label}</h3>
                    <div className="muted">{classroomName}</div>
                </div>
                <button className="modal-close-button" type="button" aria-label="Закрыть" onClick={close}>×</button>
            </div>
            <div className="classroom-actions">{children(close)}</div>
        </dialog>
    </>;
}
