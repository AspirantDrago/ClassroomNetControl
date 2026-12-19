import type { DisplaySettings } from "../../config/displaySettings";
import {Fragment, type ReactNode, type FormEvent, useCallback, useEffect, useMemo, useState} from "react";
import {
    type AdminRole,
    type AdminUser,
    type AdminWorkstation,
    type Classroom,
    type ClassroomDirectoryEntry,
    getAdminClassroomDirectory,
    deleteAdminAccount,
    type CurrentPrincipal,
    createAdminUser,
    createAdminWorkstation,
    extractErrorDetail,
    getAdminRoles,
    getAdminUsers,
    getAdminWorkstations,
    updateAdminUser,
    updateAdminUserClassrooms,
    updateAdminWorkstation,
    updateAdminWorkstationClassrooms,
} from "../../api";
import {
    ROLE_TEACHER,
    ROLE_WORKSTATION,
    canManageUsers,
    canManageWorkstations,
    getManageableUserRoles,
} from "../../auth/permissions";
import { REFRESH_INTERVALS } from "../../config/refreshIntervals";
import "./AdminAccessPage.css";

type AdminAccessPageProps = {
    principal: CurrentPrincipal;
    displaySettings: DisplaySettings;
    classrooms: Classroom[];
};

type PageTab = "users" | "workstations";

type PresenceAware = {
    online?: boolean;
};


type UserFormState = {
    mode: "create" | "edit";
    user: AdminUser | null;
    username: string;
    password: string;
    displayName: string;
    role: string;
    isActive: boolean;
    classroomIds: number[];
};

type WorkstationFormState = {
    mode: "create" | "edit";
    workstation: AdminWorkstation | null;
    name: string;
    ipAddress: string;
    isActive: boolean;
    classroomIds: number[];
};

export function AdminAccessPage(props: AdminAccessPageProps) {
    const {principal, classrooms} = props;

    const userManagementAllowed = canManageUsers(principal);
    const workstationManagementAllowed = canManageWorkstations(principal);

    const initialTab: PageTab = userManagementAllowed ? "users" : "workstations";

    const [activeTab, setActiveTab] = useState<PageTab>(initialTab);
    const [classroomDirectory, setClassroomDirectory] = useState<ClassroomDirectoryEntry[]>([]);
    const classroomById = useMemo(() => new Map(classroomDirectory.map(room => [room.id, room])), [classroomDirectory]);
    const [roles, setRoles] = useState<AdminRole[]>([]);
    const [users, setUsers] = useState<AdminUser[]>([]);
    const [workstations, setWorkstations] = useState<AdminWorkstation[]>([]);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [userForm, setUserForm] = useState<UserFormState | null>(null);
    const [workstationForm, setWorkstationForm] =
        useState<WorkstationFormState | null>(null);

    const manageableUserRoles = useMemo(() => {
        const allowedRoles = new Set(getManageableUserRoles(principal));
        const existingRoles = roles.map((role) => role.name);
        const filteredExistingRoles = existingRoles.filter((role) =>
            allowedRoles.has(role),
        );

        if (filteredExistingRoles.length > 0) {
            return filteredExistingRoles;
        }

        return [...allowedRoles];
    }, [principal, roles]);

    const loadDirectory = useCallback(() => Promise.all([
        getAdminRoles(),
        userManagementAllowed ? getAdminUsers() : Promise.resolve([]),
        workstationManagementAllowed ? getAdminWorkstations() : Promise.resolve([]),
        getAdminClassroomDirectory(),
    ]).then(([loadedRoles, loadedUsers, loadedWorkstations, loadedDirectory]) => {
        setError(null);
        setClassroomDirectory(loadedDirectory);
        setRoles(loadedRoles);
        setUsers(loadedUsers);
        setWorkstations(loadedWorkstations);
    }).catch(err => {
        setError(extractErrorDetail(err));
    }).finally(() => setLoading(false)), [userManagementAllowed, workstationManagementAllowed]);

    function reload() {
        setLoading(true);
        setError(null);
        return loadDirectory();
    }

    const refreshPresence = useCallback(async () => {
        try {
            const [loadedUsers, loadedWorkstations] = await Promise.all([
                userManagementAllowed ? getAdminUsers() : Promise.resolve([]),
                workstationManagementAllowed
                    ? getAdminWorkstations()
                    : Promise.resolve([]),
            ]);

            setUsers(loadedUsers);
            setWorkstations(loadedWorkstations);
        } catch {
            // Оставляем последнее успешно загруженное состояние.
        }
    }, [userManagementAllowed, workstationManagementAllowed]);

    useEffect(() => {
        void loadDirectory();

        const intervalId = window.setInterval(() => {
            if (document.visibilityState === "visible") {
                void refreshPresence();
            }
        }, REFRESH_INTERVALS.adminPresence);

        return () => window.clearInterval(intervalId);
    }, [loadDirectory, refreshPresence]);

    function openCreateUserForm() {
        const defaultRole = manageableUserRoles[0] ?? "teacher";

        setError(null);
        setUserForm({
            mode: "create",
            user: null,
            username: "",
            password: "",
            displayName: "",
            role: defaultRole,
            isActive: true,
            classroomIds: [],
        });
    }

    function openEditUserForm(user: AdminUser) {
        setError(null);
        setUserForm({
            mode: "edit",
            user,
            username: user.username,
            password: "",
            displayName: user.display_name,
            role: user.role,
            isActive: user.is_active,
            classroomIds: user.classroom_ids,
        });
    }

    function openCreateWorkstationForm() {
        setError(null);
        setWorkstationForm({
            mode: "create",
            workstation: null,
            name: "",
            ipAddress: "",
            isActive: true,
            classroomIds: [],
        });
    }

    function openEditWorkstationForm(workstation: AdminWorkstation) {
        setError(null);
        setWorkstationForm({
            mode: "edit",
            workstation,
            name: workstation.name,
            ipAddress: workstation.ip_address,
            isActive: workstation.is_active,
            classroomIds: workstation.classroom_ids,
        });
    }

    async function handleUserSubmit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();

        if (userForm === null) {
            return;
        }

        const username = userForm.username.trim();
        const password = userForm.password.trim();
        const displayName = userForm.displayName.trim();
        const role = userForm.role.trim();
        const classroomIds = role === ROLE_TEACHER ? userForm.classroomIds : [];

        if (!username || !displayName || !role) {
            setError("Заполните username, отображаемое имя и роль.");
            return;
        }

        if (userForm.mode === "create" && !password) {
            setError("Для нового пользователя нужен пароль.");
            return;
        }

        setBusy(true);
        setError(null);

        try {
            if (userForm.mode === "create") {
                await createAdminUser({
                    username,
                    password,
                    display_name: displayName,
                    role,
                    is_active: userForm.isActive,
                    classroom_ids: classroomIds,
                });
            } else if (userForm.user !== null) {
                const payload = {
                    username,
                    display_name: displayName,
                    role,
                    is_active: userForm.isActive,
                    ...(password ? {password} : {}),
                };

                await updateAdminUser(userForm.user.id, payload);
                await updateAdminUserClassrooms(
                    userForm.user.id,
                    classroomIds,
                );
            }

            setUserForm(null);
            await reload();
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setBusy(false);
        }
    }

    async function handleWorkstationSubmit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();

        if (workstationForm === null) {
            return;
        }

        const name = workstationForm.name.trim();
        const ipAddress = workstationForm.ipAddress.trim();

        if (!name || !ipAddress) {
            setError("Заполните название рабочей станции и IP-адрес.");
            return;
        }

        setBusy(true);
        setError(null);

        try {
            if (workstationForm.mode === "create") {
                await createAdminWorkstation({
                    name,
                    ip_address: ipAddress,
                    role: ROLE_WORKSTATION,
                    is_active: workstationForm.isActive,
                    classroom_ids: workstationForm.classroomIds,
                });
            } else if (workstationForm.workstation !== null) {
                await updateAdminWorkstation(workstationForm.workstation.id, {
                    name,
                    ip_address: ipAddress,
                    role: ROLE_WORKSTATION,
                    is_active: workstationForm.isActive,
                });
                await updateAdminWorkstationClassrooms(
                    workstationForm.workstation.id,
                    workstationForm.classroomIds,
                );
            }

            setWorkstationForm(null);
            await reload();
        } catch (err) {
            setError(extractErrorDetail(err));
        } finally {
            setBusy(false);
        }
    }

    const canDelete = principal.principal_type !== "workstation" && ["admin", "superadmin"].includes(principal.role ?? "");
    async function deleteAccount(kind: "users" | "workstations", id: number) {
        if (busy || !window.confirm("Удалить учётную запись полностью вместе с назначениями аудиторий? Это действие необратимо.")) return;
        setBusy(true); setError(null);
        try {
            await deleteAdminAccount(kind, id);
            if (kind === "users") setUserForm(null); else setWorkstationForm(null);
            await reload();
        } catch (err) {setError(extractErrorDetail(err));}
        finally {setBusy(false);}
    }
    const userEditor = (userForm && (
                        <UserForm
                            form={userForm}
                            roles={manageableUserRoles}
                            classrooms={getChecklistClassrooms(classrooms, classroomDirectory, userForm.user?.classroom_ids ?? [])}
                            busy={busy}
                            onChange={setUserForm}
                            onCancel={() => setUserForm(null)}
                            onSubmit={handleUserSubmit}
                            error={error}
                            onDelete={canDelete && userForm.user && !userForm.user.is_active && (principal.role === "superadmin" || !["admin", "superadmin"].includes(userForm.user.role)) ? () => void deleteAccount("users", userForm.user!.id) : undefined}
                        />
                    ));
    const workstationEditor = (workstationForm && (
                        <WorkstationForm
                            form={workstationForm}
                            classrooms={getChecklistClassrooms(classrooms, classroomDirectory, workstationForm.workstation?.classroom_ids ?? [])}
                            busy={busy}
                            onChange={setWorkstationForm}
                            onCancel={() => setWorkstationForm(null)}
                            onSubmit={handleWorkstationSubmit}
                            error={error}
                            onDelete={canDelete && workstationForm.workstation && !workstationForm.workstation.is_active ? () => void deleteAccount("workstations", workstationForm.workstation!.id) : undefined}
                        />
                    ));
    useEffect(() => {
        const kind = activeTab === "users" ? "users" : "workstations";
        const id = kind === "users" ? userForm?.user?.id : workstationForm?.workstation?.id;
        if (id !== undefined) document.querySelector(`[data-account-row="${kind}:${id}"]`)?.scrollIntoView({block: "start", behavior: "smooth"});
    }, [activeTab, userForm?.user?.id, workstationForm?.workstation?.id]);

    return (
        <section className="admin-access-page">
            <div className="admin-access-header">
                <div>
                    <h2>Пользователи и рабочие станции</h2>
                    <p className="muted">
                        Управление ролями, доступом к аудиториям и автоматической
                        авторизацией по IP.
                    </p>
                </div>

                <button
                    className="secondary-button"
                    disabled={loading || busy}
                    onClick={reload}
                >
                    Обновить
                </button>
            </div>

            <div className="admin-access-tabs">
                {userManagementAllowed && (
                    <button
                        className={activeTab === "users" ? "tab active-tab" : "tab"}
                        onClick={() => setActiveTab("users")}
                    >
                        Пользователи
                    </button>
                )}

                {workstationManagementAllowed && (
                    <button
                        className={
                            activeTab === "workstations" ? "tab active-tab" : "tab"
                        }
                        onClick={() => setActiveTab("workstations")}
                    >
                        Рабочие станции
                    </button>
                )}
            </div>

            {error && !userForm && !workstationForm && <pre className="error-box">{error}</pre>}
            {loading && <div className="loading">Загрузка...</div>}

            {activeTab === "users" && userManagementAllowed && (
                <div className="admin-card">
                    <div className="admin-card-header">
                        <h3>Пользователи</h3>
                        <button
                            className="primary-button"
                            disabled={busy || manageableUserRoles.length === 0}
                            onClick={openCreateUserForm}
                        >
                            Новый пользователь
                        </button>
                    </div>

                    {userForm?.mode === "create" && userEditor}

                    <UsersTable users={users.filter(user => user.is_active || ((principal.role === "admin" || principal.role === "superadmin") && props.displaySettings.showInactiveUsers))} classrooms={classroomById} onEdit={openEditUserForm} editingId={userForm?.user?.id} editor={userEditor}/>
                </div>
            )}

            {activeTab === "workstations" && workstationManagementAllowed && (
                <div className="admin-card">
                    <div className="admin-card-header">
                        <h3>Рабочие станции</h3>
                        <button
                            className="primary-button"
                            disabled={busy}
                            onClick={openCreateWorkstationForm}
                        >
                            Новая рабочая станция
                        </button>
                    </div>

                    {workstationForm?.mode === "create" && workstationEditor}

                    <WorkstationsTable
                        workstations={workstations.filter(workstation => workstation.is_active || ((principal.role === "admin" || principal.role === "superadmin") && props.displaySettings.showInactiveWorkstations))}
                        classrooms={classroomById}
                        onEdit={openEditWorkstationForm}
                        editingId={workstationForm?.workstation?.id} editor={workstationEditor}
                    />
                </div>
            )}
        </section>
    );
}

type UserFormProps = {
    form: UserFormState;
    roles: string[];
    classrooms: ClassroomDirectoryEntry[];
    busy: boolean;
    onChange: (form: UserFormState) => void;
    onCancel: () => void;
    onSubmit: (event: FormEvent<HTMLFormElement>) => void;
    onDelete?: () => void;
    error?: string | null;
};

function UserForm(props: UserFormProps) {
    const {form, roles, classrooms, busy, onChange, onCancel, onSubmit} = props;

    return (
        <form className="admin-form" onSubmit={onSubmit}>
            {props.error && <div className="error-box" role="alert">{props.error}</div>}
            <div className="admin-form-grid">
                <label>
                    Username
                    <input
                        value={form.username}
                        onChange={(event) =>
                            onChange({...form, username: event.target.value})
                        }
                        placeholder="user"
                    />
                </label>

                <label>
                    <div>
                        Пароль {form.mode === "edit" &&
                        <span className="muted">(не менять - оставить пустым)</span>}
                    </div>
                    <input
                        type="password"
                        value={form.password}
                        onChange={(event) =>
                            onChange({...form, password: event.target.value})
                        }
                        placeholder="пароль"
                    />
                </label>

                <label>
                    Отображаемое имя
                    <input
                        value={form.displayName}
                        onChange={(event) =>
                            onChange({...form, displayName: event.target.value})
                        }
                        placeholder="Имя Фамилия"
                    />
                </label>

                <label>
                    Роль
                    <select
                        value={form.role}
                        onChange={(event) => {
                            const nextRole = event.target.value;

                            onChange({
                                ...form,
                                role: nextRole,
                                classroomIds:
                                    nextRole === ROLE_TEACHER ? form.classroomIds : [],
                            });
                        }}
                    >
                        {roles.map((role) => (
                            <option key={role} value={role}>
                                {formatRole(role)}
                            </option>
                        ))}
                    </select>
                </label>
            </div>
            <div>
                <label className="admin-checkbox-row">
                    <input
                        type="checkbox"
                        checked={form.isActive}
                        onChange={(event) =>
                            onChange({...form, isActive: event.target.checked})
                        }
                    />
                    Активен
                </label>
            </div>

            {form.role === ROLE_TEACHER && (
                <ClassroomChecklist
                    classrooms={classrooms}
                    selectedIds={form.classroomIds}
                    onChange={(classroomIds) => onChange({...form, classroomIds})}
                />
            )}

            <div className="admin-form-actions">
                {props.onDelete && <button type="button" className="danger-button" disabled={busy} onClick={props.onDelete}>Удалить полностью</button>}
                <button className="primary-button" disabled={busy} type="submit">
                    Сохранить
                </button>
                <button
                    className="secondary-button"
                    disabled={busy}
                    type="button"
                    onClick={onCancel}
                >
                    Отмена
                </button>
            </div>
        </form>
    );
}

type WorkstationFormProps = {
    form: WorkstationFormState;
    classrooms: ClassroomDirectoryEntry[];
    busy: boolean;
    onChange: (form: WorkstationFormState) => void;
    onCancel: () => void;
    onSubmit: (event: FormEvent<HTMLFormElement>) => void;
    onDelete?: () => void;
    error?: string | null;
};

function WorkstationForm(props: WorkstationFormProps) {
    const {form, classrooms, busy, onChange, onCancel, onSubmit} = props;

    return (
        <form className="admin-form" onSubmit={onSubmit}>
            {props.error && <div className="error-box" role="alert">{props.error}</div>}
            <div className="admin-form-grid">
                <label>
                    Название
                    <input
                        value={form.name}
                        onChange={(event) =>
                            onChange({...form, name: event.target.value})
                        }
                        placeholder="Workstation name"
                    />
                </label>

                <label>
                    IP-адрес
                    <input
                        value={form.ipAddress}
                        onChange={(event) =>
                            onChange({...form, ipAddress: event.target.value})
                        }
                        placeholder="192.168.0.1"
                    />
                </label>
            </div>

            <div>
                <label className="admin-checkbox-row">
                    <input
                        type="checkbox"
                        checked={form.isActive}
                        onChange={(event) =>
                            onChange({...form, isActive: event.target.checked})
                        }
                    />
                    Активна
                </label>
            </div>

            <ClassroomChecklist
                classrooms={classrooms}
                selectedIds={form.classroomIds}
                onChange={(classroomIds) => onChange({...form, classroomIds})}
            />

            <div className="admin-form-actions">
                {props.onDelete && <button type="button" className="danger-button" disabled={busy} onClick={props.onDelete}>Удалить полностью</button>}
                <button className="primary-button" disabled={busy} type="submit">
                    Сохранить
                </button>
                <button
                    className="secondary-button"
                    disabled={busy}
                    type="button"
                    onClick={onCancel}
                >
                    Отмена
                </button>
            </div>
        </form>
    );
}

function getChecklistClassrooms(
    visible: Classroom[],
    directory: ClassroomDirectoryEntry[],
    assignedIds: number[],
): ClassroomDirectoryEntry[] {
    const rooms = new Map<number, ClassroomDirectoryEntry>(
        visible.filter(room => !room.is_service).map(room => [room.id, room]),
    );
    const assigned = new Set(assignedIds);
    for (const room of directory) {
        if (!room.is_active && assigned.has(room.id)) rooms.set(room.id, room);
    }
    // Use original assignments, so an unchecked inactive room stays visible
    // until saving or cancelling, and can be checked again in the same form.
    return [...rooms.values()];
}


type ClassroomChecklistProps = {
    classrooms: ClassroomDirectoryEntry[];
    selectedIds: number[];
    onChange: (classroomIds: number[]) => void;
};

function ClassroomChecklist(props: ClassroomChecklistProps) {
    const {classrooms, selectedIds, onChange} = props;
    const selectedSet = new Set(selectedIds);

    function toggle(classroomId: number, checked: boolean) {
        const next = new Set(selectedIds);

        if (checked) {
            next.add(classroomId);
        } else {
            next.delete(classroomId);
        }

        onChange([...next].sort((left, right) => left - right));
    }

    return (
        <div className="classroom-checklist">
            <div className="classroom-checklist-title">Назначенные аудитории</div>

            {classrooms.length === 0 ? (
                <div className="muted">Нет доступных аудиторий.</div>
            ) : (
                <div className="classroom-checklist-grid">
                    {classrooms.map((classroom) => (
                            <label
                                key={classroom.id}
                            >
                                <input
                                    type="checkbox"
                                    checked={selectedSet.has(classroom.id)}
                                    onChange={(event) =>
                                        toggle(classroom.id, event.target.checked)
                                    }
                                />
                                <span title={classroom.is_active ? undefined : "Аудитория деактивирована"}>
                                    {classroom.is_active ? classroom.name : <s>{classroom.name}</s>}
                                </span>
                            </label>
                            )
                        )}
                </div>
            )}
        </div>
    );
}

type UsersTableProps = {
    users: AdminUser[];
    classrooms: Map<number, ClassroomDirectoryEntry>;
    onEdit: (user: AdminUser) => void;
    editingId?: number;
    editor: ReactNode;
};

function UsersTable(props: UsersTableProps) {
    const {users, classrooms, onEdit} = props;

    if (users.length === 0) {
        return <div className="muted">Пользователи не найдены.</div>;
    }

    return (
        <div className="admin-table-wrapper">
            <table>
                <thead>
                <tr>
                    <th>Username</th>
                    <th>Имя</th>
                    <th>Роль</th>
                    <th>Аудитории</th>
                    <th>Last login</th>
                    <th>Действие</th>
                </tr>
                </thead>
                <tbody>
                {users.map((user) => (
                    <Fragment key={user.id}>
                    <tr data-account-row={`users:${user.id}`}
                        className={getPresenceRowClass(
                            user.is_active,
                            (user as AdminUser & PresenceAware).online,
                        )}
                    >
                        <td>{user.username}</td>
                        <td>{user.display_name}</td>
                        <td>{formatRole(user.role)}</td>
                        <td>{user.role === ROLE_TEACHER ? <ClassroomNames ids={user.classroom_ids} classrooms={classrooms}/> : "-"}</td>
                        <td>{formatDate(user.last_login_at)}</td>
                        <td>
                            <button
                                className="secondary-button compact-button"
                                onClick={() => onEdit(user)}
                            >
                                Изменить
                            </button>
                        </td>
                    </tr>
                    {props.editingId === user.id && <tr className="account-editor-row"><td colSpan={6}>{props.editor}</td></tr>}
                    </Fragment>
                ))}
                </tbody>
            </table>
        </div>
    );
}

type WorkstationsTableProps = {
    workstations: AdminWorkstation[];
    classrooms: Map<number, ClassroomDirectoryEntry>;
    onEdit: (workstation: AdminWorkstation) => void;
    editingId?: number;
    editor: ReactNode;
};

function WorkstationsTable(props: WorkstationsTableProps) {
    const {workstations, classrooms, onEdit} = props;

    if (workstations.length === 0) {
        return <div className="muted">Рабочие станции не найдены.</div>;
    }

    return (
        <div className="admin-table-wrapper">
            <table>
                <thead>
                <tr>
                    <th>Название</th>
                    <th>IP</th>
                    <th>Аудитории</th>
                    <th>Last seen</th>
                    <th>Действие</th>
                </tr>
                </thead>
                <tbody>
                {workstations.map((workstation) => (
                    <Fragment key={workstation.id}>
                    <tr data-account-row={`workstations:${workstation.id}`}
                        className={getPresenceRowClass(
                            workstation.is_active,
                            (workstation as AdminWorkstation & PresenceAware).online,
                        )}
                    >
                        <td>{workstation.name}</td>
                        <td>{workstation.ip_address}</td>
                        <td><ClassroomNames ids={workstation.classroom_ids} classrooms={classrooms}/></td>
                        <td>{formatDate(workstation.last_seen_at)}</td>
                        <td>
                            <button
                                className="secondary-button compact-button"
                                onClick={() => onEdit(workstation)}
                            >
                                Изменить
                            </button>
                        </td>
                    </tr>
                    {props.editingId === workstation.id && <tr className="account-editor-row"><td colSpan={5}>{props.editor}</td></tr>}
                    </Fragment>
                ))}
                </tbody>
            </table>
        </div>
    );
}

function getPresenceRowClass(
    isEnabled: boolean,
    online: boolean | undefined,
): string | undefined {
    if (!isEnabled) {
        return "user-item__disabled";
    }

    return online === true ? "user-item__online" : undefined;
}

function ClassroomNames({ids, classrooms}: {ids: number[]; classrooms: Map<number, ClassroomDirectoryEntry>}) {
    if (!ids.length) return <>-</>;
    return <>{ids.map((id, index) => {
        const room = classrooms.get(id);
        return <Fragment key={id}>
            {index > 0 && ", "}
            {room?.is_active === false
                ? <s title="Аудитория деактивирована">{room.name}</s>
                : room?.name ?? "Недоступная аудитория"}
        </Fragment>;
    })}</>;
}

function formatDate(value: string | null): string {
    if (!value) {
        return "-";
    }

    return new Date(value).toLocaleString().replace(",", "");
}

function formatRole(role: string): string {
    const labels: Record<string, string> = {
        superadmin: "superadmin",
        admin: "admin",
        moderator: "moderator",
        teacher: "teacher",
        workstation: "workstation",
    };

    return labels[role] ?? role;
}
