import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import {
    downloadMaintenanceDatabaseBackup,
    extractErrorDetail,
    getMaintenanceContainerLogs,
    getMaintenanceContainers,
    restartMaintenanceContainer,
    uploadMaintenanceDatabaseBackup,
    type DockerVolumeStatus,
    type MaintenanceContainerStatus,
    type MaintenanceHostResources,
    type MaintenanceDiskResources,
} from "../../api";
import { REFRESH_INTERVALS } from "../../config/refreshIntervals";
import "./MaintenancePage.css";

type LogsTail = 100 | 1000 | 10000;

type LogsDialogState = {
    container: MaintenanceContainerStatus;
    tail: LogsTail;
    logs: string;
    loading: boolean;
    exporting: boolean;
    message: string | null;
    error: string | null;
};

type RestartDialogState = {
    container: MaintenanceContainerStatus;
    busy: boolean;
    error: string | null;
    phase: string | null;
};

export function MaintenancePage() {
    const [volumes, setVolumes] = useState<DockerVolumeStatus[] | null | undefined>(undefined);
    const [disk, setDisk] = useState<MaintenanceDiskResources | null>(null);
    const [host, setHost] = useState<MaintenanceHostResources | null>(null);
    const [containers, setContainers] = useState<MaintenanceContainerStatus[]>([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [logsDialog, setLogsDialog] = useState<LogsDialogState | null>(null);
    const [backupFile, setBackupFile] = useState<File | null>(null);
    const [backupLoading, setBackupLoading] = useState(false);
    const [backupMessage, setBackupMessage] = useState<string | null>(null);
    const [backupError, setBackupError] = useState<string | null>(null);
    const [restartDialog, setRestartDialog] = useState<RestartDialogState | null>(null);
    const [restartMessage, setRestartMessage] = useState<string | null>(null);
    const pendingRestartStatusesRef = useRef(new Map<string, PendingContainerRestart>());
    const containerStatusRequestRef = useRef(0);
    const restartConfirmRef = useRef(false);
    const logsRequestRef = useRef(0);
    const logsContentRef = useRef<HTMLPreElement | null>(null);
    const backupInputRef = useRef<HTMLInputElement | null>(null);

    async function loadContainers() {
        const requestId = ++containerStatusRequestRef.current;
        setLoading(true);
        setError(null);

        try {
            const data = await getMaintenanceContainers();
            if (requestId === containerStatusRequestRef.current) {
                setContainers(mergeRestartStatuses(data.containers, pendingRestartStatusesRef.current));
                setHost(data.host ?? null);
                setVolumes(data.volumes ?? null);
                setDisk(data.disk ?? null);
            }
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setLoading(false);
        }
    }

    function openRestartDialog(container: MaintenanceContainerStatus) {
        if (canRestartContainer(container) && !pendingRestartStatusesRef.current.has(container.id)) {
            setRestartDialog({ container, busy: false, error: null, phase: null });
        }
    }

    async function handleRestartContainer(downloadLogs: boolean) {
        if (!restartDialog || restartConfirmRef.current) {
            return;
        }
        const container = restartDialog.container;
        restartConfirmRef.current = true;
        setRestartDialog({ ...restartDialog, busy: true, error: null,
            phase: downloadLogs ? "Сохранение всех логов..." : "Отправка запроса..." });
        setRestartMessage(null);
        setError(null);

        try {
            if (downloadLogs) {
                const data = await getMaintenanceContainerLogs(container.id, "all");
                downloadContainerLogs(container.name, data.logs, "all");
            }

            pendingRestartStatusesRef.current.set(container.id, {
                startedAt: container.started_at, accepted: false,
            });
            ++containerStatusRequestRef.current;
            setContainers((current) => mergeRestartStatuses(current, pendingRestartStatusesRef.current));
            setRestartDialog((current) => current && ({ ...current, phase: "Отправка запроса..." }));
            await restartMaintenanceContainer(container.id);
            const pending = pendingRestartStatusesRef.current.get(container.id);
            if (pending) {
                pending.accepted = true;
            }
            ++containerStatusRequestRef.current;
            setRestartDialog(null);
            setRestartMessage(`Запрос перезапуска «${container.name}» принят. Состояние обновится автоматически.`);
        } catch (err) {
            const wasPending = pendingRestartStatusesRef.current.delete(container.id);
            if (wasPending) {
                ++containerStatusRequestRef.current;
                setContainers((current) => current.map((item) => item.id === container.id ? container : item));
            }
            setRestartDialog((current) => current && ({ ...current, busy: false,
                phase: null, error: extractErrorDetail(err) }));
        } finally {
            restartConfirmRef.current = false;
        }
    }

    async function openLogs(container: MaintenanceContainerStatus, tail: LogsTail = 100) {
        const requestId = ++logsRequestRef.current;
        setLogsDialog({
            container,
            tail,
            logs: "",
            loading: true,
            exporting: false,
            message: null,
            error: null,
        });

        try {
            const data = await getMaintenanceContainerLogs(container.id, tail);

            setLogsDialog((current) => {
                if (logsRequestRef.current !== requestId || current?.container.id !== container.id) {
                    return current;
                }

                return {
                    ...current,
                    tail,
                    logs: data.logs,
                    loading: false,
                    error: null,
                };
            });
        } catch (err) {
            setLogsDialog((current) => {
                if (logsRequestRef.current !== requestId || current?.container.id !== container.id) {
                    return current;
                }

                return {
                    ...current,
                    tail,
                    loading: false,
                    error: extractErrorDetail(err),
                };
            });
        }
    }

    const closeLogs = useCallback(() => {
        ++logsRequestRef.current;
        setLogsDialog(null);
    }, []);

    function handleLogsTailChange(tail: LogsTail) {
        if (!logsDialog) {
            return;
        }

        void openLogs(logsDialog.container, tail);
    }

    async function handleExportLogs(action: "copy" | "download", all: boolean) {
        if (!logsDialog || logsDialog.loading || logsDialog.exporting) {
            return;
        }

        const dialog = logsDialog;
        const requestId = logsRequestRef.current;
        setLogsDialog({ ...dialog, exporting: true, message: null, error: null });

        try {
            const logs = all
                ? (await getMaintenanceContainerLogs(dialog.container.id, "all")).logs
                : dialog.logs;

            if (logsRequestRef.current !== requestId) {
                return;
            }

            if (action === "copy") {
                await copyLogsToClipboard(logs);
            } else {
                downloadContainerLogs(dialog.container.name, logs, all ? "all" : `last-${dialog.tail}`);
            }

            if (logsRequestRef.current === requestId) {
                setLogsDialog((current) => current && ({
                    ...current,
                    message: action === "copy"
                        ? (all ? "Все логи скопированы." : "Показанные логи скопированы.")
                        : (all ? "Все логи сохранены." : "Показанные логи сохранены."),
                }));
            }
        } catch (err) {
            if (logsRequestRef.current === requestId) {
                setLogsDialog((current) => current && ({ ...current, error: extractErrorDetail(err) }));
            }
        } finally {
            if (logsRequestRef.current === requestId) {
                setLogsDialog((current) => current && ({ ...current, exporting: false }));
            }
        }
    }

    function handleBackupFileChange(event: ChangeEvent<HTMLInputElement>) {
        const file = event.target.files?.[0] ?? null;
        setBackupFile(file);
        setBackupMessage(null);
        setBackupError(null);
    }

    async function handleDownloadBackup() {
        setBackupLoading(true);
        setBackupMessage(null);
        setBackupError(null);

        try {
            const data = await downloadMaintenanceDatabaseBackup();
            const filename = data.filename ?? buildFallbackBackupFilename();
            const url = window.URL.createObjectURL(data.blob);
            const link = document.createElement("a");

            link.href = url;
            link.download = filename;
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);

            setBackupMessage(`Резервная копия сохранена: ${filename}`);
        } catch (err) {
            setBackupError(extractErrorDetail(err));
        } finally {
            setBackupLoading(false);
        }
    }

    async function handleUploadBackup() {
        if (!backupFile) {
            return;
        }

        const confirmed = window.confirm(
            "Загрузить резервную копию? Текущие данные баз PostgreSQL будут заменены данными из выбранного архива.",
        );

        if (!confirmed) {
            return;
        }

        setBackupLoading(true);
        setBackupMessage(null);
        setBackupError(null);

        try {
            const data = await uploadMaintenanceDatabaseBackup(backupFile);
            const databasesText = data.databases.length > 0
                ? ` Базы: ${data.databases.join(", ")}.`
                : "";

            setBackupMessage(
                `Резервная копия загружена: ${data.filename} (${formatBytes(data.size_bytes)}).${databasesText}`,
            );
            setBackupFile(null);

            if (backupInputRef.current) {
                backupInputRef.current.value = "";
            }
        } catch (err) {
            setBackupError(extractErrorDetail(err));
        } finally {
            setBackupLoading(false);
        }
    }

    useEffect(() => {
        let cancelled = false;

        async function loadInitial() {
            const requestId = ++containerStatusRequestRef.current;
            setLoading(true);
            setError(null);

            try {
                const data = await getMaintenanceContainers();

                if (!cancelled && requestId === containerStatusRequestRef.current) {
                    setContainers(mergeRestartStatuses(data.containers, pendingRestartStatusesRef.current));
                    setHost(data.host ?? null);
                    setVolumes(data.volumes ?? null);
                    setDisk(data.disk ?? null);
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

        void loadInitial();

        const timerId = window.setInterval(() => {
            if (document.visibilityState !== "visible") {
                return;
            }

            const requestId = ++containerStatusRequestRef.current;
            getMaintenanceContainers()
                .then((data) => {
                    if (!cancelled && requestId === containerStatusRequestRef.current) {
                        setContainers(mergeRestartStatuses(data.containers, pendingRestartStatusesRef.current));
                        setHost(data.host ?? null);
                        setVolumes(data.volumes ?? null);
                        setDisk(data.disk ?? null);
                    }
                })
                .catch(() => {
                    // Ошибку фонового обновления не показываем поверх текущего состояния.
                });
        }, REFRESH_INTERVALS.maintenance);

        return () => {
            cancelled = true;
            window.clearInterval(timerId);
        };
    }, []);

    const logsOpen = logsDialog !== null;
    useEffect(() => {
        if (!logsOpen) return;

        function handleKeyDown(event: KeyboardEvent) {
            if (event.key === "Escape") {
                closeLogs();
            }
        }

        window.addEventListener("keydown", handleKeyDown);

        return () => {
            window.removeEventListener("keydown", handleKeyDown);
        };
    }, [logsOpen, closeLogs]);

    useEffect(() => {
        if (!logsOpen || !logsContentRef.current) return;

        const frame = requestAnimationFrame(() => {
            if (!logsContentRef.current) {
                return;
            }

            logsContentRef.current.scrollTop = logsContentRef.current.scrollHeight;
        });
        return () => cancelAnimationFrame(frame);
    }, [
        logsOpen,
        logsDialog?.container.id,
        logsDialog?.tail,
        logsDialog?.logs,
        logsDialog?.loading,
    ]);

    const totals = useMemo(() => {
        const isStarting = (container: MaintenanceContainerStatus) =>
            ["created", "restarting"].includes(container.state) || (container.state === "running" && container.health === "starting");
        const runningCount = containers.filter(container => container.state === "running" && !isStarting(container)).length;
        const stoppedCount = containers.filter(container => ["exited", "dead", "removing"].includes(container.state)).length;
        const startingCount = containers.filter(isStarting).length;

        const cpu = containers.reduce((sum, container) => sum + (container.cpu_percent ?? 0), 0) / 100;
        const memory = containers.reduce((sum, container) => sum + (container.memory_usage_bytes ?? 0), 0);

        return {
            runningCount,
            stoppedCount,
            startingCount,
            cpu,
            memory,
        };
    }, [containers]);

    return (
        <section className="maintenance-page">
            <div className="maintenance-page__header">
                <div>
                    <h2>Обслуживание</h2>
                    <p>Резервное сохранение и восстановление, состояние контейнеров CMNC, потребление CPU и памяти</p>
                </div>

                <button
                    className="secondary-button"
                    type="button"
                    onClick={() => void loadContainers()}
                    disabled={loading}
                >
                    {loading ? "Обновление..." : "Обновить"}
                </button>
            </div>

            <div className="maintenance-backup-panel">
                <div className="maintenance-backup-panel__info">
                    <h3>Резервные копии</h3>
                    <p>Сохранение и загрузка архива с резервными копиями баз PostgreSQL.</p>
                </div>

                <div className="maintenance-backup-panel__actions">
                    <label className="secondary-button maintenance-file-button">
                        Выбрать файл
                        <input
                            ref={backupInputRef}
                            type="file"
                            accept=".tar,application/x-tar,application/octet-stream"
                            onChange={handleBackupFileChange}
                            disabled={backupLoading}
                        />
                    </label>

                    <span className="maintenance-backup-panel__filename">
                        {backupFile ? backupFile.name : "Файл не выбран"}
                    </span>

                    <button
                        className="secondary-button"
                        type="button"
                        onClick={() => void handleUploadBackup()}
                        disabled={!backupFile || backupLoading}
                    >
                        {backupLoading ? "Загрузка..." : "Загрузить резервную копию"}
                    </button>
                </div>

                <div className="maintenance-backup-panel__actions">
                    <button
                        className="primary-button"
                        type="button"
                        onClick={() => void handleDownloadBackup()}
                        disabled={backupLoading}
                    >
                        {backupLoading ? "Выполнение..." : "Сохранить резервную копию"}
                    </button>
                </div>

                {backupMessage && <div className="maintenance-backup-panel__message">{backupMessage}</div>}
                {backupError && <pre className="error-box">{backupError}</pre>}
            </div>

            <div className="maintenance-summary">
                <div className="maintenance-summary__item">
                    <span>Запущено</span>
                    <strong className={"maintenance-count--running"}>{totals.runningCount}</strong>
                </div>
                <div className="maintenance-summary__item">
                    <span>Запускается</span>
                    <strong className={totals.startingCount > 0 ? "maintenance-count--starting" : undefined}>{totals.startingCount}</strong>
                </div>
                <div className="maintenance-summary__item">
                    <span>Остановлено</span>
                    <strong className={totals.stoppedCount > 0 ? "maintenance-count--stopped" : undefined}>{totals.stoppedCount}</strong>
                </div>
                <ResourceGauge
                    title="CPU"
                    usage={totals.cpu}
                    total={host?.cpu_total_cores}
                    hostUsage={host?.cpu_used_cores}
                    format={formatCpu}
                    otherLabel="Остальные процессы"
                />
                <ResourceGauge
                    title="ОЗУ"
                    usage={totals.memory}
                    total={host?.memory_total_bytes}
                    hostUsage={host?.memory_used_bytes}
                    format={formatGigabytes}
                    otherLabel="Занято для других нужд"
                />
                <ResourceGauge
                    title="Диск"
                    usage={disk == null ? null : disk.container_bytes + disk.image_bytes + disk.cache_bytes + disk.volume_bytes}
                    total={disk?.total_bytes}
                    hostUsage={disk?.used_bytes}
                    format={formatBytes}
                    otherLabel="Остальные данные"
                    usageDetail={disk ? [
                        "Записываемые слои — " + formatBytes(disk.container_bytes),
                        "Образы — " + formatBytes(disk.image_bytes),
                        "Кэш сборок — " + formatBytes(disk.cache_bytes),
                        "Тома — " + formatBytes(disk.volume_bytes),
                    ].join("\n") : undefined}
                    note={disk ? (disk.partial ? "Оценка · часть данных не отнесена к CMNC" : "Оценка · общие слои и кэш учтены в остатке") : undefined}
                />
            </div>

            {restartMessage && <div className="maintenance-restart-message" role="status">{restartMessage}</div>}
            {error && <pre className="error-box">{error}</pre>}

            <div className="maintenance-table-wrap" role="region" aria-label="Контейнеры CMNC" tabIndex={0}>
                <table className="maintenance-table">
                    <thead>
                        <tr>
                            <th>Контейнер</th>
                            <th className="maintenance-restart-cell" aria-label="Перезапуск" />
                            <th>Состояние</th>
                            <th>Health</th>
                            <th>CPU</th>
                            <th>Память</th>
                            <th className="maintenance-disk-heading" title="Файлы образа и записываемого слоя, без подключённых томов">
                                На диске
                                <span>(Записываемый слой)</span>
                            </th>
                            <th title="Накопленные счётчики чтения и записи на блочных устройствах">Дисковый<br />ввод/вывод</th>
                            <th title="Накопленные счётчики приёма и передачи">Сетевой<br />ввод/вывод</th>
                            <th>Docker status</th>
                            <th>Образ</th>
                        </tr>
                    </thead>
                    <tbody>
                        {containers.map((container) => (
                            <tr key={container.id}>
                                <td>
                                    <div className="maintenance-container-cell">
                                        <button
                                            className="maintenance-logs-button"
                                            type="button"
                                            title="Показать логи"
                                            aria-label={`Показать логи ${container.name}`}
                                            onClick={() => void openLogs(container)}
                                        >
                                            ▼
                                        </button>
                                        <div className="maintenance-container-name">
                                            {container.name}
                                            {container.restart_error && (
                                                <div className="maintenance-restart-error" role="alert">
                                                    {container.restart_error}
                                                </div>
                                            )}
                                        </div>
                                    </div>
                                </td>
                                <td className="maintenance-restart-cell">
                                    {canRestartContainer(container) && (
                                        <button
                                            className="maintenance-restart-button"
                                            type="button"
                                            title={`Перезапустить ${container.name}`}
                                            aria-label={`Перезапустить контейнер ${container.name}`}
                                            onClick={() => openRestartDialog(container)}
                                        >
                                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none"
                                                stroke="currentColor" strokeWidth="2" strokeLinecap="round"
                                                strokeLinejoin="round" aria-hidden="true">
                                                <path d="M20 7v5h-5" />
                                                <path d="M20 12a8 8 0 1 0-2.3 5.7M20 12l-3-3" />
                                            </svg>
                                        </button>
                                    )}
                                </td>
                                <td>
                                    <span className={getStateBadgeClassName(container)}>
                                        {container.state_label}
                                    </span>
                                </td>
                                <td>
                                    <span className={getHealthClassName(container.health)}>
                                        {formatHealth(container.health)}
                                    </span>
                                </td>
                                <td className="maintenance-cpu">{formatPercent(container.cpu_percent)}</td>
                                <td className="maintenance-io">{formatOptionalBytes(container.memory_usage_bytes)}</td>
                                <td className="maintenance-io">
                                    {formatOptionalBytes(container.disk_size_bytes)}
                                    {container.disk_writable_bytes != null && (
                                        <span>({formatBytes(container.disk_writable_bytes)})</span>
                                    )}
                                </td>
                                <td className="maintenance-io">
                                    <span>Чтение {formatOptionalBytes(container.disk_read_bytes)}</span>
                                    <span>Запись {formatOptionalBytes(container.disk_write_bytes)}</span>
                                </td>
                                <td className="maintenance-io">
                                    <span>Приём {formatOptionalBytes(container.network_rx_bytes)}</span>
                                    <span>Передача {formatOptionalBytes(container.network_tx_bytes)}</span>
                                </td>
                                <td className="maintenance-muted">{container.docker_status || "-"}</td>
                                <td className="maintenance-image" title={container.image}>
                                    {container.image ? container.image.replace(/(^|@)(sha256:[0-9a-f]{12})[0-9a-f]+$/i, "$1$2") : "-"}
                                </td>
                            </tr>
                        ))}

                        {containers.length === 0 && !loading && (
                            <tr>
                                <td colSpan={11} className="maintenance-empty">
                                    Контейнеры не найдены.
                                </td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>

            <DockerVolumesTable volumes={volumes} />

            {restartDialog && (
                <RestartContainerDialog dialog={restartDialog}
                    onConfirm={(downloadLogs) => void handleRestartContainer(downloadLogs)}
                    onCancel={() => setRestartDialog(null)} />
            )}

            {logsDialog && (
                <div className="maintenance-logs-backdrop" onClick={closeLogs}>
                    <div
                        className="maintenance-logs-dialog"
                        role="dialog"
                        aria-modal="true"
                        aria-label={`Логи контейнера ${logsDialog.container.name}`}
                        onClick={(event) => event.stopPropagation()}
                    >
                        <div className="maintenance-logs-dialog__header">
                            <div>
                                <h3>Логи контейнера</h3>
                                <p>{logsDialog.container.name}</p>
                            </div>
                            <button
                                className="maintenance-logs-dialog__close"
                                type="button"
                                onClick={closeLogs}
                                aria-label="Закрыть"
                            >
                                ×
                            </button>
                        </div>

                        <div className="maintenance-logs-dialog__toolbar">
                            <label>
                                Последние строки
                                <select
                                    value={logsDialog.tail}
                                    onChange={(event) => handleLogsTailChange(Number(event.target.value) as LogsTail)}
                                    disabled={logsDialog.loading || logsDialog.exporting}
                                >
                                    <option value={100}>100</option>
                                    <option value={1000}>1000</option>
                                    <option value={10000}>10000</option>
                                </select>
                            </label>

                            <div className="maintenance-logs-dialog__actions">
                                <div className="maintenance-logs-dialog__action-group">
                                    <button
                                        className="secondary-button maintenance-logs-dialog__action"
                                        type="button"
                                        title="Копировать показанные логи"
                                        aria-label="Копировать показанные логи"
                                        onClick={() => void handleExportLogs("copy", false)}
                                        disabled={logsDialog.loading || logsDialog.exporting}
                                    >
                                        <LogsActionIcon action="copy" />
                                    </button>
                                    <button
                                        className="secondary-button maintenance-logs-dialog__action"
                                        type="button"
                                        title="Копировать все доступные логи контейнера"
                                        aria-label="Копировать все логи контейнера"
                                        onClick={() => void handleExportLogs("copy", true)}
                                        disabled={logsDialog.loading || logsDialog.exporting}
                                    >
                                        <LogsActionIcon action="copy" />
                                        <span>всё</span>
                                    </button>
                                </div>
                                <span className="maintenance-logs-dialog__separator" aria-hidden="true" />
                                <div className="maintenance-logs-dialog__action-group">
                                    <button
                                        className="secondary-button maintenance-logs-dialog__action"
                                        type="button"
                                        title="Скачать показанные логи"
                                        aria-label="Скачать показанные логи"
                                        onClick={() => void handleExportLogs("download", false)}
                                        disabled={logsDialog.loading || logsDialog.exporting}
                                    >
                                        <LogsActionIcon action="download" />
                                    </button>
                                    <button
                                        className="secondary-button maintenance-logs-dialog__action"
                                        type="button"
                                        title="Скачать все доступные логи контейнера"
                                        aria-label="Скачать все логи контейнера"
                                        onClick={() => void handleExportLogs("download", true)}
                                        disabled={logsDialog.loading || logsDialog.exporting}
                                    >
                                        <LogsActionIcon action="download" />
                                        <span>всё</span>
                                    </button>
                                </div>
                                <span className="maintenance-logs-dialog__separator" aria-hidden="true" />
                                <button
                                    className="secondary-button"
                                    type="button"
                                    onClick={() => void openLogs(logsDialog.container, logsDialog.tail)}
                                    disabled={logsDialog.loading || logsDialog.exporting}
                                >
                                    {logsDialog.loading ? "Загрузка..." : "Обновить логи"}
                                </button>
                            </div>
                        </div>

                        <div className="maintenance-logs-dialog__feedback" role="status" aria-live="polite">
                            {logsDialog.exporting ? "Подготовка логов..." : logsDialog.message}
                        </div>
                        {logsDialog.error && <pre className="error-box">{logsDialog.error}</pre>}

                        <pre
                            ref={logsContentRef}
                            className="maintenance-logs-content"
                        >
                            {logsDialog.loading && !logsDialog.logs
                                ? "Загрузка логов..."
                                : logsDialog.logs || "Логи пустые."}
                        </pre>
                    </div>
                </div>
            )}
        </section>
    );
}

function LogsActionIcon({ action }: { action: "copy" | "download" }) {
    return (
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            {action === "copy" ? (
                <>
                    <rect x="9" y="9" width="12" height="12" rx="2" />
                    <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
                </>
            ) : (
                <>
                    <path d="M12 3v12m-5-5 5 5 5-5" />
                    <path d="M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5" />
                </>
            )}
        </svg>
    );
}

async function copyLogsToClipboard(logs: string): Promise<void> {
    if (navigator.clipboard?.writeText) {
        try {
            await navigator.clipboard.writeText(logs);
            return;
        } catch {
            // Use the fallback when clipboard access is unavailable or denied.
        }
    }

    const focusedElement = document.activeElement;
    const textarea = document.createElement("textarea");
    textarea.value = logs;
    textarea.readOnly = true;
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);

    try {
        textarea.select();
        if (!document.execCommand("copy")) {
            throw new Error("Не удалось скопировать логи. Скачайте их в файл.");
        }
    } finally {
        textarea.remove();
        if (focusedElement instanceof HTMLElement) {
            focusedElement.focus({ preventScroll: true });
        }
    }
}

type PendingContainerRestart = { startedAt: string | null; accepted: boolean };

function mergeRestartStatuses(
    containers: MaintenanceContainerStatus[],
    pendingRestarts: Map<string, PendingContainerRestart>,
): MaintenanceContainerStatus[] {
    return containers.map((container) => {
        const pending = pendingRestarts.get(container.id);
        if (!pending) {
            return container;
        }
        const newStart = container.started_at !== null && container.started_at !== pending.startedAt;
        if (pending.accepted && (container.restart_error || newStart)) {
            pendingRestarts.delete(container.id);
            return container;
        }
        return { ...container, state: "restarting", state_label: "запускается",
            health: "starting", docker_status: "Перезапуск...", restart_error: null };
    });
}

function downloadContainerLogs(containerName: string, logs: string, scope: string): void {
    const name = containerName.replace(/[^a-zA-Z0-9_.-]/g, "_");
    const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
    const url = window.URL.createObjectURL(new Blob([logs], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${name}_${scope}_${timestamp}.log`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => window.URL.revokeObjectURL(url), 1000);
}

function RestartContainerDialog({ dialog, onConfirm, onCancel }: {
    dialog: RestartDialogState;
    onConfirm: (downloadLogs: boolean) => void;
    onCancel: () => void;
}) {
    const dialogRef = useRef<HTMLDivElement | null>(null);
    const cancelRef = useRef<HTMLButtonElement | null>(null);
    const busyRef = useRef(dialog.busy);
    const cancelCallbackRef = useRef(onCancel);
    useLayoutEffect(() => {
        busyRef.current = dialog.busy;
        cancelCallbackRef.current = onCancel;
    }, [dialog.busy, onCancel]);

    useEffect(() => {
        const previousFocus = document.activeElement;
        cancelRef.current?.focus();
        function handleKeyDown(event: KeyboardEvent) {
            if (event.key === "Escape") {
                event.preventDefault();
                if (!busyRef.current) cancelCallbackRef.current();
            }
            if (event.key === "Tab") {
                const buttons = dialogRef.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)");
                if (!buttons?.length) {
                    event.preventDefault();
                    return;
                }
                const first = buttons[0];
                const last = buttons[buttons.length - 1];
                if (event.shiftKey && document.activeElement === first) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            }
        }
        document.addEventListener("keydown", handleKeyDown);
        return () => {
            document.removeEventListener("keydown", handleKeyDown);
            if (previousFocus instanceof HTMLElement && previousFocus.isConnected) {
                previousFocus.focus({ preventScroll: true });
            }
        };
    }, []);

    return (
        <div className="maintenance-restart-backdrop" onClick={() => !dialog.busy && onCancel()}>
            <div ref={dialogRef} className="maintenance-restart-dialog" role="alertdialog"
                aria-modal="true" aria-labelledby="restart-dialog-title"
                aria-describedby="restart-dialog-description" aria-busy={dialog.busy}
                onClick={(event) => event.stopPropagation()}>
                <h3 id="restart-dialog-title">Перезапуск контейнера</h3>
                <p id="restart-dialog-description">
                    Перезапустить <strong>{dialog.container.name}</strong>?
                    Перед перезапуском можно сохранить все доступные логи контейнера.
                </p>
                {dialog.error && <div className="error-box" role="alert">{dialog.error}</div>}
                <div className="maintenance-restart-dialog__progress" role="status">{dialog.phase}</div>
                <div className="maintenance-restart-dialog__actions">
                    <button className="maintenance-restart-confirm" type="button"
                        disabled={dialog.busy} onClick={() => onConfirm(false)}>Перезапустить</button>
                    <button className="secondary-button" type="button" disabled={dialog.busy}
                        onClick={() => onConfirm(true)}>Перезапустить и скачать все логи</button>
                    <button ref={cancelRef} className="secondary-button" type="button"
                        disabled={dialog.busy} onClick={onCancel}>Отмена</button>
                </div>
            </div>
        </div>
    );
}

function canRestartContainer(container: MaintenanceContainerStatus): boolean {
    return (container.state !== "running" || container.health !== "starting")
        && ["running", "exited", "dead", "paused"].includes(container.state);
}

function getStateBadgeClassName(container: MaintenanceContainerStatus): string {
    if (container.state === "running" && container.health !== "starting") {
        return "maintenance-status maintenance-status--running";
    }

    if (["created", "restarting"].includes(container.state) || container.health === "starting") {
        return "maintenance-status maintenance-status--starting";
    }

    if (["exited", "dead", "removing"].includes(container.state)) {
        return "maintenance-status maintenance-status--stopped";
    }

    return "maintenance-status";
}

function getHealthClassName(health: string | null): string {
    switch (health) {
        case "starting":
            return "maintenance-status maintenance-status--starting";
        case "healthy":
            return "maintenance-status maintenance-status--health";
        case "unhealthy":
            return "maintenance-status maintenance-status--error";
        default:
            return "";
    }
}

function formatHealth(health: string | null): string {
    switch (health) {
        case "starting":
            return "запускается";
        case "healthy":
            return "здоров";
        case "unhealthy":
            return "ошибка";
        case null:
            return "-";
        default:
            return health;
    }
}

function formatPercent(value: number | null): string {
    if (value === null) {
        return "-";
    }

    return `${value.toFixed(2)} %`;
}

function formatOptionalBytes(bytes?: number | null): string {
    return bytes == null ? "—" : formatBytes(bytes);
}

function formatBytes(bytes: number): string {
    const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
    let value = bytes;
    let unitIndex = 0;

    while (value >= 1024 && unitIndex < units.length - 1) {
        value /= 1024;
        unitIndex += 1;
    }

    if (unitIndex === 0) {
        return `${value} ${units[unitIndex]}`;
    }

    return `${value.toFixed(1)} ${units[unitIndex]}`;
}


function buildFallbackBackupFilename(): string {
    const now = new Date();
    const pad = (value: number) => value.toString().padStart(2, "0");

    return [
        "cmnc_databases_",
        now.getFullYear(),
        "-",
        pad(now.getMonth() + 1),
        "-",
        pad(now.getDate()),
        "_",
        pad(now.getHours()),
        "-",
        pad(now.getMinutes()),
        "-",
        pad(now.getSeconds()),
        ".tar",
    ].join("");
}


const resourceNumber = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

const cpuNumber = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function formatCpu(cores: number) {
    return cpuNumber.format(cores);
}

function formatGigabytes(bytes: number) {
    return resourceNumber.format(bytes / 1024 ** 3) + " ГБ";
}

function ResourceGauge({ title, usage, total, hostUsage, format, otherLabel, usageDetail, note }: {
    title: string;
    usage: number | null;
    total?: number | null;
    hostUsage?: number | null;
    format: (value: number) => string;
    otherLabel: string;
    usageDetail?: string;
    note?: string;
}) {
    const share = total && total > 0 ? Math.min((usage ?? 0) / total, 1) : 0;
    const otherUsage = hostUsage == null || usage == null ? null : Math.max(0, hostUsage - usage);
    const otherShare = total && total > 0 && otherUsage != null ? Math.min(otherUsage / total, 1 - share) : 0;
    const centerX = 110;
    const centerY = 103;
    const radius = 94;
    const outerRadius = radius + 32.5 / 2;
    const arc = "M 16 103 A 94 94 0 0 1 204 103";
    const otherAngle = Math.PI * otherShare;
    const sectorEndX = centerX + outerRadius * Math.cos(otherAngle);
    const sectorEndY = centerY - outerRadius * Math.sin(otherAngle);
    const otherSector = [
        "M", centerX, centerY,
        "H", centerX + outerRadius,
        "A", outerRadius, outerRadius, 0, 0, 0, sectorEndX, sectorEndY,
        "Z",
    ].join(" ");

    return (
        <div className="maintenance-summary__item maintenance-gauge">
            <h3>{title}</h3>
            <div className="maintenance-gauge__dial">
                <svg viewBox="-2 -9 224 121" role="img" aria-label={title + " — шкала нагрузки"}>
                    <path className="maintenance-gauge__track" d={arc} />
                    {share > 0 && usage != null && (
                        <path className="maintenance-gauge__cmnc" d={arc} pathLength={1} strokeDasharray={share + " 1"}>
                            <title>{"CMNC — " + format(usage)}</title>
                        </path>
                    )}
                    {otherShare > 0 && otherUsage != null && (
                        <path className="maintenance-gauge__other" d={otherSector}>
                            <title>{otherLabel + " — " + format(otherUsage)}</title>
                        </path>
                    )}
                    {total != null && total > 0 && (
                        <g className="maintenance-gauge__needle" aria-hidden="true">
                            <path d="M 28 103 L 110 99 L 110 107 Z"
                                transform={`rotate(${share * 180} ${centerX} ${centerY})`} />
                            <circle cx={centerX} cy={centerY} r={6} />
                        </g>
                    )}
                </svg>
                <div className="maintenance-gauge__values">
                    <strong title={usageDetail ?? "Потребление CMNC"}>{usage == null ? "—" : format(usage)}</strong>
                    <strong title="Всего">{total == null ? "—" : format(total)}</strong>
                </div>
            </div>
            <div className="maintenance-gauge__legend">
                <span className="maintenance-gauge__legend-cmnc">CMNC</span>
                <span className="maintenance-gauge__legend-other">
                    {otherLabel}{otherUsage == null ? " — нет данных" : " — " + format(otherUsage)}
                </span>
            </div>
            {note && <span className="maintenance-gauge__note">{note}</span>}
        </div>
    );
}


function DockerVolumesTable({ volumes }: { volumes: DockerVolumeStatus[] | null | undefined }) {
    const [ascending, setAscending] = useState(false);
    const sorted = [...(volumes ?? [])].sort((a, b) => {
        if (a.size_bytes == null) return b.size_bytes == null ? a.name.localeCompare(b.name) : 1;
        if (b.size_bytes == null) return -1;
        return (ascending ? a.size_bytes - b.size_bytes : b.size_bytes - a.size_bytes) || a.name.localeCompare(b.name);
    });

    return (
        <section className="maintenance-volumes">
            <h3 id="maintenance-volumes-title">Тома Docker</h3>
            <div className="maintenance-table-wrap" role="region" aria-labelledby="maintenance-volumes-title" tabIndex={0}>
                <table className="maintenance-table maintenance-volumes-table">
                    <thead>
                        <tr>
                            <th scope="col">Том</th>
                            <th scope="col">Состояние</th>
                            <th scope="col" aria-sort={ascending ? "ascending" : "descending"}>
                                <button type="button" className="maintenance-volume-sort" onClick={() => setAscending(value => !value)}>
                                    Размер <span aria-hidden="true">{ascending ? "↑" : "↓"}</span>
                                </button>
                            </th>
                            <th scope="col">Контейнеры</th>
                            <th scope="col">Путь в контейнере</th>
                        </tr>
                    </thead>
                    <tbody>
                        {sorted.map(volume => (
                            <tr key={volume.name}>
                                <th scope="row" title={volume.name}>
                                    {/^[0-9a-f]{64}$/i.test(volume.name) ? volume.name.slice(0, 12) : volume.name}
                                </th>
                                <td>
                                    <span className={volume.mounts.length > 0 ? "maintenance-volume-tag maintenance-volume-tag--attached" : "maintenance-volume-tag"}>
                                        {volume.mounts.length > 0 ? "Подключён" : "Не подключён"}
                                    </span>
                                </td>
                                <td>{formatOptionalBytes(volume.size_bytes)}</td>
                                <td>
                                    {volume.mounts.length === 0 ? "—" : volume.mounts.map((mount) => (
                                        <div key={JSON.stringify([mount.container, mount.destination])}>{mount.container}</div>
                                    ))}
                                </td>
                                <td>
                                    {volume.mounts.length === 0 ? "—" : volume.mounts.map((mount) => (
                                        <div key={JSON.stringify([mount.container, mount.destination])}>{mount.destination}</div>
                                    ))}
                                </td>
                            </tr>
                        ))}
                        {sorted.length === 0 && (
                            <tr>
                                <td colSpan={5} className="maintenance-empty">
                                    {volumes === undefined ? "Загрузка…" : volumes === null ? "Не удалось получить список томов." : "Тома не найдены."}
                                </td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>
        </section>
    );
}
