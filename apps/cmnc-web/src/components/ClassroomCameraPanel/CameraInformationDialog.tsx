import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { extractErrorDetail, getClassroomCameraInformation, type CameraInformation } from "../../api";
import { copyText } from "../../clipboard";

type Props = {
    classroomId: number;
    cameraId: number;
    name: string;
    onClose: () => void;
};

export function CameraInformationDialog({classroomId, cameraId, name, onClose}: Props) {
    const titleId = useId();
    const ref = useRef<HTMLDialogElement>(null);
    const [report, setReport] = useState<CameraInformation | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [copyStatus, setCopyStatus] = useState("");

    useEffect(() => {
        const dialog = ref.current;
        if (!dialog) return;
        dialog.showModal();
        return () => dialog.close();
    }, []);

    useEffect(() => {
        const controller = new AbortController();
        void getClassroomCameraInformation(classroomId, cameraId, controller.signal)
            .then((report) => {
                if (!controller.signal.aborted) setReport(report);
            })
            .catch((error: unknown) => {
                if (!controller.signal.aborted) setError(extractErrorDetail(error));
            });
        return () => controller.abort();
    }, [classroomId, cameraId]);

    async function copyReport() {
        if (!report || !ref.current) return;
        try {
            await copyText(JSON.stringify({camera: name, ...report}, null, 2), ref.current);
            setCopyStatus("Скопировано");
        } catch (error) {
            setCopyStatus(extractErrorDetail(error));
        }
    }

    return createPortal(
        <dialog
            ref={ref}
            className="classroom-camera-info-dialog"
            aria-labelledby={titleId}
            onCancel={(event) => {
                event.preventDefault();
                onClose();
            }}
        >
            <header className="classroom-camera-info-dialog__header">
                <h3 id={titleId}>{name} — информация ONVIF</h3>
                <button type="button" className="secondary-button" disabled={!report} onClick={() => void copyReport()}>
                    Скопировать
                </button>
                <button type="button" className="secondary-button" aria-label="Закрыть" onClick={onClose}>×</button>
            </header>
            <div className="classroom-camera-info-dialog__content">
                <span className="muted" role="status">{copyStatus}</span>
                {error && <p role="alert" className="classroom-camera-panel__error">{error}</p>}
                {!report && !error && <p role="status">Получение информации от камеры…</p>}
                {report?.partial && <p className="muted">Получена часть сведений.</p>}
                {(report?.unavailable_requests ?? 0) > 0 && (
                    <p className="muted">Запросов без ответа или с ошибкой — {report?.unavailable_requests}.</p>
                )}
                {report?.sections.map((section) => (
                    <details key={section.name} open={section.name === "Устройство"}>
                        <summary>{section.name}</summary>
                        {section.entries.map(({operation, target, data}) => (
                            <details key={JSON.stringify([operation, target])} open={operation === "GetDeviceInformation"}>
                                <summary>{operation}{target && ` · ${target}`}</summary>
                                <pre>{JSON.stringify(data, null, 2)}</pre>
                            </details>
                        ))}
                    </details>
                ))}
            </div>
        </dialog>,
        document.body,
    );
}
