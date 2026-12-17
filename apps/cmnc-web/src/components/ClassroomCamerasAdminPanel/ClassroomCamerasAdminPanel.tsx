import { type FormEvent, type MouseEvent, type PointerEvent, useEffect, useMemo, useRef, useState } from "react";

import {
    type AdminClassroomCamera,
    type AdminClassroomCameraCreateRequest,
    type CameraQuality,
    type CameraQualityInfo,
    createAdminClassroomCamera,
    deleteAdminClassroomCamera,
    extractErrorDetail,
    getAdminClassroomCameras,
    reorderAdminClassroomCameras,
    testAdminClassroomCamera,
    updateAdminClassroomCamera,
} from "../../api";
import { cameraQualityLabel } from "../../config/cameraQuality";
import "./ClassroomCamerasAdminPanel.css";

type ClassroomCamerasAdminPanelProps = {
    classroomId: number;
    onChanged: () => void | Promise<void>;
};

type CameraFormState = {
    mode: "create" | "edit";
    camera: AdminClassroomCamera | null;
    name: string;
    isEnabled: boolean;
    protocol: "rtsp" | "onvif";
    onvifHost: string;
    onvifPort: string;
    onvifUsername: string;
    onvifPassword: string;
    rtspMainStream: string;
    rtspSubStream: string;
    defaultQuality: CameraQuality;
};

function emptyStringToNull(value: string): string | null {
    const normalized = value.trim();
    return normalized === "" ? null : normalized;
}

function buildCameraConnection(form: CameraFormState) {
    if (form.protocol === "onvif") {
        return {
            default_quality: form.defaultQuality,
            onvif: {
                host: form.onvifHost.trim(),
                port: Number(form.onvifPort),
                username: form.onvifUsername,
                password: form.onvifPassword,
            },
        };
    }

    return {
        onvif: null,
        rtsp_main_stream: emptyStringToNull(form.rtspMainStream),
        rtsp_sub_stream: emptyStringToNull(form.rtspSubStream),
        default_quality: form.defaultQuality,
    };
}

function buildPayload(form: CameraFormState): AdminClassroomCameraCreateRequest {
    const name = form.name.trim();
    if (name === "") throw new Error("Название камеры обязательно.");

    const connection = buildCameraConnection(form);
    if (form.isEnabled && !connection.onvif && !connection.rtsp_main_stream && !connection.rtsp_sub_stream) {
        throw new Error("Для включённой камеры нужно указать хотя бы один RTSP-поток.");
    }
    return {...connection, name, is_enabled: form.isEnabled};
}

function connectionKey(form: CameraFormState): string {
    const {default_quality: _, ...connection} = buildCameraConnection(form);
    return JSON.stringify(connection);
}

function formQualities(form: CameraFormState, tested?: CameraQualityInfo): CameraQualityInfo {
    if (tested) return tested;

    if (form.protocol === "onvif") {
        const saved = form.camera;
        const endpoint = saved?.onvif;
        if (endpoint && !form.onvifPassword && endpoint.host.toLowerCase() === form.onvifHost.trim().toLowerCase()
            && endpoint.port === Number(form.onvifPort) && endpoint.username === form.onvifUsername) {
            return {qualities: saved.qualities ?? [], quality_resolutions: saved.quality_resolutions, default_quality: saved.default_quality};
        }
        return {qualities: [], default_quality: "sub"};
    }

    const qualities: CameraQuality[] = [];
    if (form.rtspMainStream.trim()) qualities.push("main");
    if (form.rtspSubStream.trim()) qualities.push("sub");
    return {qualities, default_quality: qualities.includes("sub") ? "sub" : "main"};
}

function getStreamLabels(camera: AdminClassroomCamera): string[] {
    if (camera.onvif) {
        const qualities = camera.qualities ?? [];
        return qualities.map((quality) =>
            cameraQualityLabel(quality, camera.quality_resolutions?.[quality], qualities).toLowerCase(),
        );
    }

    const streams: string[] = [];
    if (camera.rtsp_main_stream) streams.push("main");
    if (camera.rtsp_sub_stream) streams.push("sub");
    return streams;
}

function CameraStreamsCell({camera}: {camera: AdminClassroomCamera}) {
    const protocol = camera.onvif ? "ONVIF" : "RTSP";
    const streams = getStreamLabels(camera);

    return (
        <td>
            <span className="classroom-cameras-admin-panel__protocol" data-protocol={protocol}>
                {protocol}
            </span>
            {streams.length > 0 ? (
                <ul className="classroom-cameras-admin-panel__streams">
                    {streams.map((stream) => <li key={stream}>{stream}</li>)}
                </ul>
            ) : (
                <div className="classroom-cameras-admin-panel__streams-empty">Нет потоков</div>
            )}
        </td>
    );
}

export function ClassroomCamerasAdminPanel({
    classroomId,
    onChanged,
}: ClassroomCamerasAdminPanelProps) {
    const [cameras, setCameras] = useState<AdminClassroomCamera[]>([]);
    const [loading, setLoading] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [form, setForm] = useState<CameraFormState | null>(null);
    const [tested, setTested] = useState<{key: string; info: CameraQualityInfo} | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    const activeTest = form && tested?.key === connectionKey(form) ? tested.info : undefined;
    const qualityInfo = form ? formQualities(form, activeTest) : undefined;
    const availableQualities = qualityInfo?.qualities ?? [];
    const selectedQuality = form && availableQualities.includes(form.defaultQuality)
        ? form.defaultQuality
        : qualityInfo?.default_quality;
    const dialogRef = useRef<HTMLDialogElement>(null);
    const tableBodyRef = useRef<HTMLTableSectionElement>(null);
    const dragRef = useRef<{id: number; pointer: number; startY: number} | null>(null);
    const [drag, setDrag] = useState<{id: number; target: number} | null>(null);
    const lastTap = useRef<{id: number; at: number; x: number; y: number} | null>(null);
    const formOpen = form !== null;

    useEffect(() => {
        if (formOpen && dialogRef.current && !dialogRef.current.open) {
            dialogRef.current.showModal();
        }
    }, [formOpen]);

    const sortedCameras = useMemo(() => {
        return [...cameras].sort((left, right) => {
            if (left.sort_order !== right.sort_order) {
                return left.sort_order - right.sort_order;
            }

            return left.id - right.id;
        });
    }, [cameras]);

    useEffect(() => {
        let cancelled = false;

        async function loadCameras(): Promise<void> {
            setLoading(true);
            setError(null);

            try {
                const data = await getAdminClassroomCameras(classroomId);

                if (!cancelled) {
                    setCameras(data);
                }
            } catch (err) {
                if (!cancelled) {
                    setError(extractErrorDetail(err));
                }
            } finally {
                if (!cancelled) {
                    setLoading(false);
                }
            }
        }

        setForm(null);
        void loadCameras();

        return () => {
            cancelled = true;
        };
    }, [classroomId]);

    async function reloadAfterChange(): Promise<void> {
        const data = await getAdminClassroomCameras(classroomId);
        setCameras(data);
        await onChanged();
    }

    async function moveCamera(cameraId: number, targetId: number) {
        if (busy || cameraId === targetId) return;

        const order = sortedCameras.map((camera) => camera.id);
        const from = order.indexOf(cameraId);
        const to = order.indexOf(targetId);
        if (from < 0 || to < 0) return;
        order.splice(from, 1);
        order.splice(to, 0, cameraId);
        setBusy(true);
        setError(null);
        try {
            setCameras(await reorderAdminClassroomCameras(classroomId, order));
            await onChanged();
        } catch (err) {
            setError(extractErrorDetail(err));
            try {
                setCameras(await getAdminClassroomCameras(classroomId));
            } catch {
                // Keep the last known list if the server is still unreachable.
            }
        } finally {
            setBusy(false);
        }
    }

    function startDrag(event: PointerEvent<HTMLButtonElement>, cameraId: number) {
        if (busy || !event.isPrimary || event.button !== 0 || sortedCameras.length < 2) return;
        dragRef.current = {id: cameraId, pointer: event.pointerId, startY: event.clientY};
        event.currentTarget.setPointerCapture(event.pointerId);
    }

    function dragTarget(clientY: number): number | undefined {
        const rows = tableBodyRef.current?.rows;
        if (!rows?.length) return;
        const row = Array.from(rows).find((row) => clientY < row.getBoundingClientRect().bottom)
            ?? rows[rows.length - 1];
        return Number(row.dataset.cameraId);
    }

    function updateDrag(event: PointerEvent<HTMLButtonElement>) {
        const active = dragRef.current;
        if (!active || active.pointer !== event.pointerId) return;
        if (!drag && Math.abs(event.clientY - active.startY) < 5) return;
        const scroll = tableBodyRef.current?.closest(".classroom-modal-card");
        if (scroll) {
            const rect = scroll.getBoundingClientRect();
            if (event.clientY < rect.top + 32) scroll.scrollTop -= 14;
            else if (event.clientY > rect.bottom - 32) scroll.scrollTop += 14;
        }
        const target = dragTarget(event.clientY);
        if (target !== undefined) setDrag({id: active.id, target});
    }

    function finishDrag(event: PointerEvent<HTMLButtonElement>, drop: boolean) {
        const active = dragRef.current;
        if (!active || active.pointer !== event.pointerId) return;
        dragRef.current = null;
        setDrag(null);
        const target = dragTarget(event.clientY);
        if (drop && target !== undefined && (drag || Math.abs(event.clientY - active.startY) >= 5)) {
            void moveCamera(active.id, target);
        }
    }

    function handleCameraTap(event: MouseEvent<HTMLTableRowElement>, camera: AdminClassroomCamera) {
        if (busy || form || (event.target as Element).closest("button")) return;
        if (!(event.nativeEvent instanceof globalThis.PointerEvent) || event.nativeEvent.pointerType !== "touch") return;
        const now = performance.now();
        const previous = lastTap.current;
        if (previous?.id === camera.id && now - previous.at < 350
            && Math.hypot(event.clientX - previous.x, event.clientY - previous.y) < 24) {
            lastTap.current = null;
            openEditForm(camera);
        } else {
            lastTap.current = {id: camera.id, at: now, x: event.clientX, y: event.clientY};
        }
    }

    function openCreateForm() {
        setError(null);
        setTested(null);
        setNotice(null);
        setForm({
            mode: "create",
            camera: null,
            name: "",
            isEnabled: true,
            protocol: "rtsp",
            onvifHost: "",
            onvifPort: "80",
            onvifUsername: "",
            onvifPassword: "",
            rtspMainStream: "",
            rtspSubStream: "",
            defaultQuality: "sub",
        });
    }

    function openEditForm(camera: AdminClassroomCamera) {
        setError(null);
        setTested(null);
        setNotice(null);
        setForm({
            mode: "edit",
            camera,
            name: camera.name,
            isEnabled: camera.is_enabled,
            protocol: camera.onvif ? "onvif" : "rtsp",
            onvifHost: camera.onvif?.host ?? "",
            onvifPort: String(camera.onvif?.port ?? 80),
            onvifUsername: camera.onvif?.username ?? "",
            onvifPassword: "",
            rtspMainStream: camera.rtsp_main_stream ?? "",
            rtspSubStream: camera.rtsp_sub_stream ?? "",
            defaultQuality: camera.default_quality,
        });
    }

    function closeForm() {
        if (!busy) {
            setForm(null);
        }
    }

    async function testConnection() {
        if (!form || busy) return;
        setBusy(true);
        setError(null);
        setNotice(null);
        setTested(null);
        try {
            const info = await testAdminClassroomCamera(classroomId, form.camera?.id, buildCameraConnection(form));
            setTested({key: connectionKey(form), info});
            setNotice("Проверка пройдена.");
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setBusy(false);
        }
    }

    async function saveCamera(keepOpen: boolean) {
        if (!form || busy) return;
        setBusy(true);
        setError(null);
        setNotice(null);
        try {
            const payload = buildPayload(form);
            if (availableQualities.length && selectedQuality) payload.default_quality = selectedQuality;
            if (form.protocol === "onvif" && (keepOpen || activeTest)) payload.refresh_onvif = true;
            const saved = form.camera
                ? await updateAdminClassroomCamera(classroomId, form.camera.id, payload)
                : await createAdminClassroomCamera(classroomId, payload);
            setCameras((cameras) => [...cameras.filter((camera) => camera.id !== saved.id), saved]);
            if (keepOpen) {
                openEditForm(saved);
                setNotice("Настройки применены.");
            } else {
                setForm(null);
            }
            await onChanged();
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setBusy(false);
        }
    }

    function handleSubmit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        void saveCamera(false);
    }

    async function handleDelete(camera: AdminClassroomCamera) {
        const confirmed = window.confirm(`Удалить камеру "${camera.name}"?`);

        if (!confirmed) {
            return;
        }

        setBusy(true);
        setError(null);

        try {
            await deleteAdminClassroomCamera(classroomId, camera.id);

            if (form?.camera?.id === camera.id) {
                setForm(null);
            }

            await reloadAfterChange();
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setBusy(false);
        }
    }

    const cameraForm = form && (
        <form
            className="classroom-camera-form"
            onSubmit={handleSubmit}
        >
            <div className="classroom-camera-form__header">
                <h4 id="camera-editor-title">
                    {form.mode === "create"
                        ? "Новая камера"
                        : "Редактировать камеру"}
                </h4>
            </div>

            <fieldset disabled={busy} className="classroom-camera-form__fields">
                <div className="classroom-camera-form-grid">
                    <label>
                        Название
                        <input
                            value={form.name}
                            onChange={(event) =>
                                setForm({
                                    ...form,
                                    name: event.target.value,
                                })
                            }
                            placeholder="Камера у доски"
                        />
                    </label>

                    <div className="classroom-camera-protocol" role="group" aria-labelledby="camera-protocol-label">
                        <span id="camera-protocol-label">Протокол</span>
                        <div className="classroom-camera-protocol__options">
                            {(["rtsp", "onvif"] as const).map((protocol) => (
                                <button
                                    key={protocol}
                                    type="button"
                                    className={form.protocol === protocol ? "primary-button" : "secondary-button"}
                                    aria-pressed={form.protocol === protocol}
                                    onClick={() => setForm({...form, protocol})}
                                >
                                    {protocol.toUpperCase()}
                                </button>
                            ))}
                        </div>
                    </div>
                    <label>
                        Качество по умолчанию
                        <select
                            value={availableQualities.length ? selectedQuality : ""}
                            disabled={!availableQualities.length}
                            onChange={(event) => {
                                const quality = availableQualities.find((item) => item === event.target.value);
                                if (quality) setForm({...form, defaultQuality: quality});
                            }}
                        >
                            {!availableQualities.length && <option value="">Потоки пока не определены</option>}
                            {availableQualities.map((quality) => (
                                <option key={quality} value={quality}>
                                    {cameraQualityLabel(quality, qualityInfo?.quality_resolutions?.[quality], availableQualities)}
                                </option>
                            ))}
                        </select>
                    </label>
                </div>

                {form.protocol === "rtsp" ? (
                    <div className="classroom-camera-connection-grid">
                        <label>
                            RTSP основной поток
                            <input
                                value={form.rtspMainStream}
                                onChange={(event) =>
                                    setForm({
                                        ...form,
                                        rtspMainStream: event.target.value,
                                    })
                                }
                                placeholder="rtsp://user:password@camera/stream1"
                            />
                        </label>

                        <label>
                            RTSP дополнительный поток
                            <input
                                value={form.rtspSubStream}
                                onChange={(event) =>
                                    setForm({
                                        ...form,
                                        rtspSubStream: event.target.value,
                                    })
                                }
                                placeholder="rtsp://user:password@camera/stream2"
                            />
                        </label>
                    </div>
                ) : (
                    <div className="classroom-camera-connection-grid">
                        <label>
                            Имя хоста или IP-адрес
                            <input required value={form.onvifHost}
                                onChange={event => setForm({...form, onvifHost: event.target.value})}/>
                        </label>
                        <label>
                            Порт
                            <input required type="number" min="1" max="65535" value={form.onvifPort}
                                onChange={event => setForm({...form, onvifPort: event.target.value})}/>
                        </label>
                        <label>
                            Логин
                            <input autoComplete="off" value={form.onvifUsername}
                                onChange={event => setForm({...form, onvifUsername: event.target.value})}/>
                        </label>
                        <label>
                            Пароль
                            <input type="password" autoComplete="new-password" value={form.onvifPassword}
                                placeholder={form.camera?.onvif ? "Оставьте пустым, чтобы сохранить потоки" : undefined}
                                onChange={event => setForm({...form, onvifPassword: event.target.value})}/>
                        </label>
                    </div>
                )}

                <label className="classroom-camera-enabled-checkbox">
                    <input
                        type="checkbox"
                        checked={form.isEnabled}
                        onChange={(event) =>
                            setForm({
                                ...form,
                                isEnabled: event.target.checked,
                            })
                        }
                    />
                    <span>Камера включена</span>
                </label>

            </fieldset>

            {error && <pre role="alert" className="classroom-cameras-admin-panel__error">{error}</pre>}
            {notice && <p role="status" className="classroom-cameras-admin-panel__success">{notice}</p>}

            <div className="modal-actions classroom-camera-form-actions">
                <button type="button" className="secondary-button" disabled={busy} onClick={() => void testConnection()}>
                    Тест
                </button>
                <button type="button" className="danger-button" disabled={busy} onClick={closeForm}>
                    Отмена
                </button>
                <button type="button" className="primary-button" disabled={busy} onClick={() => void saveCamera(true)}>
                    Применить
                </button>
                <button type="submit" className="success-button" disabled={busy}>
                    {form.mode === "create" ? "Создать" : "Сохранить"}
                </button>
            </div>
        </form>
    );

    return (
        <section className="classroom-cameras-admin-panel">
            <div className="classroom-cameras-admin-panel__header">
                <div>
                    <h3>Камеры</h3>
                </div>

                <button
                    type="button"
                    className="secondary-button"
                    disabled={busy}
                    onClick={openCreateForm}
                >
                    Добавить камеру
                </button>
            </div>

            {error && !form && <pre className="classroom-cameras-admin-panel__error">{error}</pre>}

            {loading ? (
                <div className="classroom-cameras-admin-panel__empty">Загрузка камер...</div>
            ) : sortedCameras.length === 0 ? (
                <div className="classroom-cameras-admin-panel__empty">
                    Для этой аудитории камеры не настроены.
                </div>
            ) : (
                <div className="classroom-cameras-admin-panel__table-wrap">
                    <table className="classroom-cameras-admin-panel__table">
                        <thead>
                            <tr>
                                <th aria-label="Перетаскивание" />
                                <th>Название</th>
                                <th>Статус</th>
                                <th>Потоки</th>
                                <th>По умолчанию</th>
                                <th />
                            </tr>
                        </thead>
                        <tbody ref={tableBodyRef}>
                            {sortedCameras.map((camera, index) => (
                                <tr key={camera.id} data-camera-id={camera.id}
                                    data-dragging={drag?.id === camera.id || undefined}
                                    data-drop={drag?.target === camera.id && drag.id !== camera.id
                                        ? (index < sortedCameras.findIndex((item) => item.id === drag.id) ? "before" : "after")
                                        : undefined}
                                    onClick={(event) => handleCameraTap(event, camera)}
                                    onDoubleClick={(event) => {
                                        if (!busy && !form && !(event.target as Element).closest("button")) openEditForm(camera);
                                    }}>
                                    <td className="classroom-cameras-admin-panel__handle-cell">
                                        <button type="button" className="classroom-cameras-admin-panel__handle"
                                            disabled={busy || sortedCameras.length < 2}
                                            aria-label={`Переместить камеру ${camera.name}`}
                                            title="Перетащите или нажмите ↑ / ↓"
                                            onPointerDown={(event) => startDrag(event, camera.id)}
                                            onPointerMove={updateDrag}
                                            onPointerUp={(event) => finishDrag(event, true)}
                                            onPointerCancel={(event) => finishDrag(event, false)}
                                            onLostPointerCapture={(event) => finishDrag(event, false)}
                                            onKeyDown={(event) => {
                                                if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
                                                event.preventDefault();
                                                const target = sortedCameras[index + (event.key === "ArrowUp" ? -1 : 1)];
                                                if (target) void moveCamera(camera.id, target.id);
                                            }}>
                                            <span aria-hidden="true" />
                                        </button>
                                    </td>
                                    <td className="classroom-cameras-admin-panel__camera-name">{camera.name}</td>
                                    <td>
                                        <span className="classroom-cameras-admin-panel__status"
                                            data-enabled={camera.is_enabled}
                                            role="img"
                                            aria-label={camera.is_enabled ? "Включена" : "Выключена"}
                                            title={camera.is_enabled ? "Включена" : "Выключена"}>
                                            <span aria-hidden="true">{camera.is_enabled ? "✓" : "×"}</span>
                                        </span>
                                    </td>
                                    <CameraStreamsCell camera={camera} />
                                    <td>{cameraQualityLabel(camera.default_quality, camera.quality_resolutions?.[camera.default_quality], camera.qualities)}</td>
                                    <td>
                                        <div className="classroom-cameras-admin-panel__row-actions">
                                            <button
                                                type="button"
                                                className="secondary-button"
                                                disabled={busy}
                                                onClick={() => openEditForm(camera)}
                                            >
                                                Изменить
                                            </button>
                                            <button
                                                type="button"
                                                className="danger-button"
                                                disabled={busy}
                                                onClick={() => void handleDelete(camera)}
                                            >
                                                Удалить
                                            </button>
                                        </div>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}

            {form && <dialog ref={dialogRef} className="classroom-camera-dialog" aria-labelledby="camera-editor-title"
                onCancel={(event) => {
                    event.preventDefault();
                    closeForm();
                }}>
                {cameraForm}
            </dialog>}
        </section>
    );
}
