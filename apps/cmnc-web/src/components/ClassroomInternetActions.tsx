import { useId, useRef } from "react";

type Props = {
    classroomName: string;
    disabled: boolean;
    onBlock?: () => void;
    onAllow?: () => void;
};

export function ClassroomInternetActions({ classroomName, disabled, onBlock, onAllow }: Props) {
    const dialog = useRef<HTMLDialogElement>(null);
    const titleId = useId();

    function run(action: () => void) {
        dialog.current?.close();
        action();
    }

    return (
        <div className="classroom-action-tiles">
            <button type="button" className="classroom-action-tile" disabled={disabled}
                aria-haspopup="dialog" onClick={() => dialog.current?.showModal()}>
                <svg viewBox="0 0 24 24" aria-hidden="true">
                    <circle cx="12" cy="12" r="9" />
                    <path d="M3 12h18" />
                    <ellipse cx="12" cy="12" rx="4" ry="9" />
                </svg>
                Интернет
            </button>
            <dialog ref={dialog} className="modal-card classroom-internet-dialog" aria-labelledby={titleId}>
                <div className="modal-header">
                    <div>
                        <h3 id={titleId}>Интернет</h3>
                        <div className="muted">{classroomName}</div>
                    </div>
                    <button className="modal-close-button" type="button" aria-label="Закрыть"
                        onClick={() => dialog.current?.close()}>×</button>
                </div>
                <div className="classroom-actions">
                    {onBlock && <button className="danger-button" type="button" disabled={disabled}
                        onClick={() => run(onBlock)}>Отключить всем Интернет</button>}
                    {onAllow && <button className="success-button" type="button" disabled={disabled}
                        onClick={() => run(onAllow)}>Включить всем Интернет</button>}
                </div>
            </dialog>
        </div>
    );
}
