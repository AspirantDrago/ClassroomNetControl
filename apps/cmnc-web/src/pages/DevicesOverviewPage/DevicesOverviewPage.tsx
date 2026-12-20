import { useEffect, useState } from "react";
import { extractErrorDetail, getDeviceOverview, runOverviewPower, type DeviceOverviewRow, type OverviewPowerAction } from "../../api";
import { bulkNotification, useNotify } from "../../components/Notifications/notificationContext";
import { formatUsername } from "../../utils/usernames";
import "./DevicesOverviewPage.css";

type Props = {canViewObserved: boolean; onOpenDevice: (row: DeviceOverviewRow) => Promise<void>};

const groups = [
    {prefix: "", items: [
        {key: "online", label: "В сети"},
        {key: "powered_on", label: "Включён", hint: "Питание подтверждается наблюдением MikroTik или свежим ответом Veyon."},
    ]},
    {prefix: "Блокировка", items: [
        {key: "wan_blocked", label: "WAN"},
        {key: "screen_blocked", label: "экрана"},
    ]},
    {prefix: "Защита от", items: [
        {key: "wan_protected", label: "блокировки WAN"},
        {key: "veyon_bulk_protected", label: "массового управления"},
        {key: "wol_protected", label: "пробуждения"},
    ]},
] as const;

type FilterKey = typeof groups[number]["items"][number]["key"];
type FilterState = "off" | "include" | "exclude";
const nextFilter: Record<FilterState, FilterState> = {off: "include", include: "exclude", exclude: "off"};
const filterDescriptions: Record<FilterState, string> = {
    off: "Фильтр выключен", include: "Включить совпадения", exclude: "Исключить совпадения",
};

const columns = [
    {key: "classroom_name", title: "Аудитория"},
    {key: "name", title: "Устройство"},
    {key: "ip", title: "IP"},
    {key: "online", title: "Состояние"},
    {key: "current_user", title: "Пользователь"},
    {key: "last_seen_at", title: "Последняя активность"},
] as const;
type SortKey = typeof columns[number]["key"];
const collator = new Intl.Collator("ru", {numeric: true, sensitivity: "base"});

function compareRows(left: DeviceOverviewRow, right: DeviceOverviewRow, key: SortKey) {
    if (key === "online") return Number(right.online) - Number(left.online);
    if (key === "last_seen_at") return (Date.parse(left.last_seen_at ?? "") || 0) - (Date.parse(right.last_seen_at ?? "") || 0);
    if (key === "current_user") return collator.compare(formatUsername(left.current_user), formatUsername(right.current_user));
    return collator.compare(left[key] ?? "", right[key] ?? "");
}

export function DevicesOverviewPage({canViewObserved, onOpenDevice}: Props) {
    const notify = useNotify();
    const [rows, setRows] = useState<DeviceOverviewRow[]>([]);
    const [selectedDevices, setSelectedDevices] = useState<Set<number>>(new Set());
    const [powerAction, setPowerAction] = useState<OverviewPowerAction | null>(null);
    const [query, setQuery] = useState("");
    const [selectedRooms, setSelectedRooms] = useState<Set<number> | null>(null);
    const [filters, setFilters] = useState<Partial<Record<FilterKey, FilterState>>>({});
    const [kind, setKind] = useState("pc");
    const [sort, setSort] = useState<{key: SortKey; descending: boolean} | null>(null);
    const [refresh, setRefresh] = useState(0);
    const [loading, setLoading] = useState(true);
    const [opening, setOpening] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        getDeviceOverview(controller.signal).then(result => {
            if (!controller.signal.aborted) setRows(result);
        }).catch(error => {
            if (!controller.signal.aborted) setError(extractErrorDetail(error));
        }).finally(() => {
            if (!controller.signal.aborted) setLoading(false);
        });
        return () => controller.abort();
    }, [refresh]);

    const rooms = new Map(rows.map(row => [row.classroom_id, row.classroom_name]));
    const search = query.trim().toLocaleLowerCase();
    const visible = rows.filter(row =>
        (selectedRooms === null || selectedRooms.has(row.classroom_id))
        && (!kind || row.kind === kind)
        && groups.every(group => group.items.every(({key}) => {
            const state = filters[key];
            return state === "include" ? row[key] === true : state !== "exclude" || row[key] !== true;
        }))
        && [row.classroom_name, row.name, row.ip, row.mac_address, row.current_user]
            .some(value => value?.toLocaleLowerCase().includes(search)));
    if (sort) visible.sort((left, right) => compareRows(left, right, sort.key) * (sort.descending ? -1 : 1));
    const selectedRoomCount = selectedRooms === null ? rooms.size : [...rooms.keys()].filter(id => selectedRooms.has(id)).length;

    function toggleRoom(id: number) {
        setSelectedRooms(current => {
            const next = new Set(current ?? rooms.keys());
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    }

    const foundPcIds = visible.filter(row => row.kind === "pc").map(row => row.id);
    const selectedPcIds = rows.filter(row => row.kind === "pc" && selectedDevices.has(row.id)).map(row => row.id);
    const selectedOutsideFilters = selectedPcIds.length - foundPcIds.filter(id => selectedDevices.has(id)).length;

    async function runPower(action: OverviewPowerAction) {
        if (powerAction || selectedPcIds.length === 0) return;
        const label = action === "wake" ? "Разбудить выбранные" : "Выключить выбранные";
        setPowerAction(action);
        try {
            const response = await runOverviewPower(action, selectedPcIds);
            const notification = bulkNotification("Все устройства", label, response);
            notify(notification.content, notification.kind);
        } catch (error) {
            notify({context: "Все устройства", action: label, items: [extractErrorDetail(error)]}, "error");
        } finally {
            setPowerAction(null);
        }
    }

    async function open(row: DeviceOverviewRow) {
        setOpening(true);
        setError(null);
        try {
            await onOpenDevice(row);
        } catch (error) {
            setError(extractErrorDetail(error));
        } finally {
            setOpening(false);
        }
    }

    return <section className="devices-overview">
        <div className="devices-overview-header">
            <h2>Все устройства</h2>
            <button type="button" className="secondary-button" disabled={loading} onClick={() => {
                setError(null);
                setLoading(true);
                setRefresh(value => value + 1);
            }}>Обновить</button>
        </div>
        <div className="devices-overview-filters">
            <input className="devices-overview-search" type="search" aria-label="Поиск устройств"
                placeholder="Имя, IP, MAC или пользователь" value={query} onChange={event => setQuery(event.target.value)} />
            <details className="devices-overview-rooms" onKeyDown={event => {
                if (event.key === "Escape" && event.currentTarget.open) {
                    event.currentTarget.open = false;
                    event.currentTarget.querySelector("summary")?.focus();
                }
            }}>
                <summary aria-label="Выбор аудиторий">{selectedRooms === null ? "Все аудитории"
                    : selectedRoomCount ? "Выбрано аудиторий: " + selectedRoomCount : "Аудитории не выбраны"}</summary>
                <div className="devices-overview-rooms-popup">
                    <div className="devices-overview-room-actions">
                        <button type="button" className="secondary-button" onClick={() => setSelectedRooms(null)}>Выбрать всё</button>
                        <button type="button" className="secondary-button" onClick={() => setSelectedRooms(new Set())}>Очистить всё</button>
                    </div>
                    <div className="devices-overview-room-options">
                        {[...rooms].map(([id, name]) => <label key={id}>
                            <input type="checkbox" checked={selectedRooms === null || selectedRooms.has(id)}
                                onChange={() => toggleRoom(id)} />
                            {name}
                        </label>)}
                    </div>
                </div>
            </details>
            <select aria-label="Тип устройства" value={kind} onChange={event => setKind(event.target.value)}>
                <option value="">Все типы</option>
                <option value="pc">ПК</option>
                <option value="non-pc">Не ПК</option>
                {canViewObserved && <option value="observed">Незакреплённые</option>}
            </select>
        </div>
        <div className="devices-overview-toggle-groups">
            {groups.map(group => <div className="devices-overview-toggle-group" key={group.prefix}>
                {group.prefix && <span className="muted">{group.prefix}</span>}
                {group.items.map(item => {
                    const state = filters[item.key] ?? "off";
                    return <button key={item.key} type="button"
                        className={"devices-overview-toggle devices-overview-toggle--" + state}
                        aria-label={group.prefix ? group.prefix + " " + item.label : item.label}
                        aria-description={filterDescriptions[state]} aria-pressed={state !== "off"}
                        title={"hint" in item ? item.hint : undefined}
                        onClick={() => setFilters(current => ({...current, [item.key]: nextFilter[current[item.key] ?? "off"]}))}>
                        {item.label}
                    </button>;
                })}
            </div>)}
        </div>
        {!loading && <p className="muted devices-overview-count" role="status">Найдено устройств: {visible.length}</p>}
        <div className="devices-overview-selection">
            <div className="devices-overview-selection-actions">
                <button type="button" className="secondary-button" disabled={foundPcIds.length === 0 || loading}
                    onClick={() => setSelectedDevices(new Set(foundPcIds))}>Выбрать все найденные</button>
                <button type="button" className="secondary-button" disabled={selectedPcIds.length === 0}
                    onClick={() => setSelectedDevices(new Set())}>Снять выбор</button>
                <span className="muted">Выбрано ПК: {selectedPcIds.length}
                    {selectedOutsideFilters > 0 && " (вне фильтра: " + selectedOutsideFilters + ")"}
                </span>
            </div>
            <div className="devices-overview-selection-actions">
                <button type="button" className="success-button" disabled={powerAction !== null || !selectedPcIds.length}
                    onClick={() => void runPower("wake")}>Разбудить выбранные</button>
                <button type="button" className="danger-button" disabled={powerAction !== null || !selectedPcIds.length}
                    onClick={() => void runPower("power-down")}>Выключить выбранные</button>
            </div>
        </div>
        {error && <p className="error-box" role="alert">{error}</p>}
        {loading && <p className="muted" role="status">Загрузка устройств…</p>}
        {!loading && visible.length === 0 && !error && <p className="muted">Устройства не найдены.</p>}
        {visible.length > 0 && <div className="devices-overview-scroll">
            <table>
                <thead><tr>
                    <th scope="col" aria-label="Выбор ПК" />
                    {columns.map(({key, title}) => {
                        const active = sort?.key === key;
                        return <th key={key} scope="col" aria-sort={active ? (sort.descending ? "descending" : "ascending") : undefined}>
                            <button type="button" className="devices-overview-sort" onClick={() => setSort({
                                key, descending: active ? !sort.descending : false,
                            })}>{title}{active && <span aria-hidden="true">{sort.descending ? " ↓" : " ↑"}</span>}</button>
                        </th>;
                    })}
                </tr></thead>
                <tbody>{visible.map(row => <tr key={row.classroom_id + ":" + row.kind + ":" + row.id}>
                    <td className="devices-overview-checkbox">
                        {row.kind === "pc" && <input type="checkbox" aria-label={"Выбрать " + row.classroom_name + ": " + row.name}
                            checked={selectedDevices.has(row.id)} onChange={event => {
                                const checked = event.currentTarget.checked;
                                setSelectedDevices(current => {
                                    const next = new Set(current);
                                    if (checked) next.add(row.id);
                                    else next.delete(row.id);
                                    return next;
                                });
                            }} />}
                    </td>
                    <td>{row.classroom_name}</td>
                    <td><button type="button" className="devices-overview-link" disabled={opening}
                        onClick={() => void open(row)}>{row.name}</button>
                        {row.kind !== "pc" && <div className="muted">{row.kind === "observed" ? "Незакреплённое" : "Не ПК"}</div>}
                    </td>
                    <td>{row.ip ?? "—"}</td>
                    <td><span className={row.online ? "devices-overview-online" : "muted"}>
                        {row.online ? "В сети" : "Не в сети"}
                    </span></td>
                    <td>{row.current_user_known ? formatUsername(row.current_user) || "—" : ""}</td>
                    <td>{row.last_seen_at ? new Date(row.last_seen_at).toLocaleString("ru-RU") : "—"}</td>
                </tr>)}</tbody>
            </table>
        </div>}
    </section>;
}
