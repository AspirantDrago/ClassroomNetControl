import { useEffect, useRef, useState } from "react";
import type { BuildInfo } from "../../api";
import "./Topbar.css";

type AppPage = "dashboard" | "account" | "access" | "maintenance" | "routers" | "settings";

type TopbarProps = {
    onPersonalLogin?: () => void;
    currentPage: AppPage;
    buildInfo: BuildInfo | null;
    onReload: () => void;
    reloadDisabled: boolean;
    onCreateClassroom: () => void;
    canCreateClassroom: boolean;
    canOpenAccessAdmin: boolean;
    canOpenMaintenance: boolean;
    canOpenSettings: boolean;
    onOpenSettings: () => void;
    canOpenRouters: boolean;
    onOpenDashboard: () => void;
    onOpenAccount: () => void;
    onOpenAccessAdmin: () => void;
    onOpenMaintenance: () => void;
    onOpenRouters: () => void;
    principalName: string;
    onLogout: () => void;
};

export function Topbar(props: TopbarProps) {
    const {
        onPersonalLogin,
        currentPage,
        buildInfo,
        onReload,
        reloadDisabled,
        onCreateClassroom,
        canCreateClassroom,
        canOpenAccessAdmin,
        canOpenMaintenance,
        canOpenRouters,
        onOpenDashboard,
        onOpenAccount,
        onOpenAccessAdmin,
        onOpenMaintenance,
        onOpenRouters,
        principalName,
        onLogout,
    } = props;

    const [menuOpen, setMenuOpen] = useState(false);
    const menuRef = useRef<HTMLDivElement | null>(null);

    useEffect(() => {
        if (onPersonalLogin || !menuOpen) {
            return;
        }

        function handlePointerDown(event: PointerEvent) {
            if (menuRef.current !== null && !menuRef.current.contains(event.target as Node)) {
                setMenuOpen(false);
            }
        }

        function handleKeyDown(event: KeyboardEvent) {
            if (event.key === "Escape") {
                setMenuOpen(false);
            }
        }

        document.addEventListener("pointerdown", handlePointerDown);
        document.addEventListener("keydown", handleKeyDown);

        return () => {
            document.removeEventListener("pointerdown", handlePointerDown);
            document.removeEventListener("keydown", handleKeyDown);
        };
    }, [menuOpen, onPersonalLogin]);

    function runMenuAction(action: () => void) {
        setMenuOpen(false);
        action();
    }

    return (
        <header className="topbar">
            <div className="topbar__main" onClick={() => runMenuAction(onOpenDashboard)}>
                <div className="topbar__logo">
                    <img src="/favicon.svg" alt="CMNC" />
                </div>
                <div>
                    <h1>Classroom MikroTik Net Control</h1>
                    <p>Управление доступом ученических ПК в WAN</p>
                    {buildInfo && (
                        <div className="topbar__build-info" title={formatBuildInfoTitle(buildInfo)}>
                            <span>{formatBuildVersion(buildInfo)}</span>
                            {buildInfo.built_at && <span>{formatBuildDate(buildInfo.built_at)}</span>}
                        </div>
                    )}
                </div>
            </div>

            {onPersonalLogin ? (
                <button
                    className="topbar-burger topbar-profile"
                    type="button"
                    aria-label="Войти в личную учётную запись"
                    title="Войти в личную учётную запись"
                    aria-haspopup="dialog"
                    onClick={onPersonalLogin}
                >
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                        <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="1.75" />
                        <circle cx="12" cy="9" r="3" fill="currentColor" />
                        <path d="M5 19a7 7 0 0 1 14 0v.5a10 10 0 0 1-14 0z" fill="currentColor" />
                    </svg>
                </button>
            ) : <div className="topbar-menu" ref={menuRef}>
                <button
                    className="topbar-burger"
                    type="button"
                    aria-label="Открыть меню"
                    aria-expanded={menuOpen}
                    onClick={() => setMenuOpen((opened) => !opened)}
                >
                    <span />
                    <span />
                    <span />
                </button>

                {menuOpen && (
                    <div className="topbar-dropdown">
                        <div className="topbar-dropdown__user">{principalName}</div>

                        <button
                            className={
                                currentPage === "account"
                                    ? "topbar-menu-item topbar-menu-item--active"
                                    : "topbar-menu-item"
                            }
                            type="button"
                            onClick={() => runMenuAction(onOpenAccount)}
                        >
                            Учётная запись
                        </button>

                        {canOpenAccessAdmin && (
                            <button
                                className={
                                    currentPage === "access"
                                        ? "topbar-menu-item topbar-menu-item--active"
                                        : "topbar-menu-item"
                                }
                                type="button"
                                onClick={() => runMenuAction(onOpenAccessAdmin)}
                            >
                                Пользователи
                            </button>
                        )}

                        {canOpenRouters && (
                            <button
                                className={
                                    currentPage === "routers"
                                        ? "topbar-menu-item topbar-menu-item--active"
                                        : "topbar-menu-item"
                                }
                                type="button"
                                onClick={() => runMenuAction(onOpenRouters)}
                            >
                                MikroTik
                            </button>
                        )}

                        {canOpenMaintenance && (
                            <button
                                className={
                                    currentPage === "maintenance"
                                        ? "topbar-menu-item topbar-menu-item--active"
                                        : "topbar-menu-item"
                                }
                                type="button"
                                onClick={() => runMenuAction(onOpenMaintenance)}
                            >
                                Обслуживание
                            </button>
                        )}

                        {props.canOpenSettings && <button type="button"
                            className={`topbar-menu-item${currentPage === "settings" ? " topbar-menu-item--active" : ""}`}
                            onClick={() => runMenuAction(props.onOpenSettings)}>Настройки</button>}

                        <div className="topbar-dropdown__separator" />

                        <button
                            className={
                                currentPage === "dashboard"
                                    ? "topbar-menu-item topbar-menu-item--active"
                                    : "topbar-menu-item"
                            }
                            type="button"
                            onClick={() => runMenuAction(onOpenDashboard)}
                        >
                            Аудитории
                        </button>

                        {currentPage === "dashboard" && canCreateClassroom && (
                            <button
                                className="topbar-menu-item"
                                type="button"
                                onClick={() => runMenuAction(onCreateClassroom)}
                            >
                                Новая аудитория
                            </button>
                        )}

                        <div className="topbar-dropdown__separator" />

                        {currentPage === "dashboard" && (
                            <button
                                className="topbar-menu-item"
                                type="button"
                                onClick={() => runMenuAction(onReload)}
                                disabled={reloadDisabled}
                            >
                                Обновить
                            </button>
                        )}

                        <div className="topbar-dropdown__separator" />

                        <button
                            className="topbar-menu-item topbar-menu-item--danger"
                            type="button"
                            onClick={() => runMenuAction(onLogout)}
                        >
                            Выйти
                        </button>
                    </div>
                )}
            </div>}
        </header>
    );
}

function formatBuildVersion(buildInfo: BuildInfo): string {
    if (buildInfo.version.trim() !== "") {
        return buildInfo.version;
    }

    return `v ${buildInfo.git_commit_count}.${buildInfo.compose_build_number}`;
}

function formatBuildDate(value: string): string {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
        return value;
    }

    return date.toLocaleString("ru-RU", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
}

function formatBuildInfoTitle(buildInfo: BuildInfo): string {
    const parts = [
        `Версия: ${formatBuildVersion(buildInfo)}`,
        `Коммитов: ${buildInfo.git_commit_count}`,
        `Сборка compose: ${buildInfo.compose_build_number}`,
    ];

    if (buildInfo.git_commit) {
        parts.push(`Git: ${buildInfo.git_commit.slice(0, 12)}`);
    }

    if (buildInfo.built_at) {
        parts.push(`Дата сборки: ${formatBuildDate(buildInfo.built_at)}`);
    }

    return parts.join("\n");
}
