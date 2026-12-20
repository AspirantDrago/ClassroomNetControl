import { useEffect, useState } from "react";
import { extractErrorDetail, getDeviceOverview, type DeviceOverviewRow } from "../../api";
import { formatUsername } from "../../utils/usernames";
import "./DevicesOverviewPage.css";

type Props = {canViewObserved: boolean; onOpenDevice: (row: DeviceOverviewRow) => Promise<void>};

export function DevicesOverviewPage({canViewObserved, onOpenDevice}: Props) {
    const [rows, setRows] = useState<DeviceOverviewRow[]>([]);
    const [query, setQuery] = useState("");
    const [room, setRoom] = useState("");
    const [network, setNetwork] = useState("");
    const [kind, setKind] = useState("");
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
        (!room || String(row.classroom_id) === room)
        && (!network || row.online === (network === "online"))
        && (!kind || row.kind === kind)
        && [row.classroom_name, row.name, row.ip, row.mac_address, row.current_user]
            .some(value => value?.toLocaleLowerCase().includes(search)));
    const online = rows.filter(row => row.online).length;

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
            <div>
                <h2>Все устройства</h2>
                {!loading && <div className="muted">В сети {online} из {rows.length}</div>}
            </div>
            <button type="button" className="secondary-button" disabled={loading} onClick={() => {
                setError(null);
                setLoading(true);
                setRefresh(value => value + 1);
            }}>Обновить</button>
        </div>
        <div className="devices-overview-filters">
            <input type="search" aria-label="Поиск устройств" placeholder="Имя, IP, MAC или пользователь"
                value={query} onChange={event => setQuery(event.target.value)} />
            <select aria-label="Аудитория" value={room} onChange={event => setRoom(event.target.value)}>
                <option value="">Все аудитории</option>
                {[...rooms].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
            <select aria-label="Состояние" value={network} onChange={event => setNetwork(event.target.value)}>
                <option value="">Все состояния</option>
                <option value="online">В сети</option>
                <option value="offline">Не в сети</option>
            </select>
            <select aria-label="Тип устройства" value={kind} onChange={event => setKind(event.target.value)}>
                <option value="">Все типы</option>
                <option value="pc">ПК</option>
                <option value="non-pc">Не ПК</option>
                {canViewObserved && <option value="observed">Незакреплённые</option>}
            </select>
        </div>
        {error && <p className="error-box" role="alert">{error}</p>}
        {loading && <p className="muted" role="status">Загрузка устройств…</p>}
        {!loading && visible.length === 0 && !error && <p className="muted">Устройства не найдены.</p>}
        {visible.length > 0 && <div className="devices-overview-scroll">
            <table>
                <thead><tr>
                    <th>Аудитория</th><th>Устройство</th><th>IP</th><th>Состояние</th>
                    <th>Пользователь</th><th>Последняя активность</th>
                </tr></thead>
                <tbody>{visible.map(row => <tr key={row.classroom_id + ":" + row.kind + ":" + row.id}>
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
