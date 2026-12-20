import { useEffect, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from "react";
import type { DashboardDevice, DeviceGridEdge } from "../../api";
import type { DeviceGridModel } from "../../utils/devices";
import { DeviceCard } from "../DeviceCard/DeviceCard";
import "./DeviceGrid.css";

export type DeviceDrop = {row: number; column: number} | {edge: DeviceGridEdge; lane: number} | "unpositioned" | "unpin";

function DropPlus() {
    return <span className="device-drop-plus" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <path d="M12 4v16M4 12h16" />
        </svg>
    </span>;
}

type DeviceGridProps = {
    deviceGrid: DeviceGridModel;
    busyDeviceId: number | null;
    onBlock: (deviceId: number) => Promise<void>;
    onAllow: (deviceId: number) => Promise<void>;
    onEdit: (device: DashboardDevice) => void;
    canControlWan: boolean;
    showThumbnails: boolean;
    onMove?: (device: DashboardDevice, target: DeviceDrop) => void;
    children?: ReactNode;
};

type PointerPosition = {pointer: number; x: number; y: number};
type DragSession = PointerPosition & {device: DashboardDevice; frame: number};

export function DeviceGrid({
    deviceGrid, busyDeviceId, onBlock, onAllow, onEdit, canControlWan, showThumbnails, onMove, children,
}: DeviceGridProps) {
    const layout = useRef<HTMLDivElement>(null);
    const hold = useRef<(PointerPosition & {timer: number}) | null>(null);
    const active = useRef<DragSession | null>(null);
    const suppressClick = useRef(false);
    const [drag, setDrag] = useState<{id: number; height: number} | null>(null);
    const [hover, setHover] = useState<string | null>(null);
    const movable = onMove !== undefined;

    function clearHold() {
        if (hold.current) window.clearTimeout(hold.current.timer);
        hold.current = null;
    }

    useEffect(() => {
        const area = layout.current;
        if (!area || !movable) return;
        function preventTouchScroll(event: TouchEvent) {
            if (active.current && event.cancelable) event.preventDefault();
        }
        area.addEventListener("touchmove", preventTouchScroll, {passive: false});
        return () => {
            area.removeEventListener("touchmove", preventTouchScroll);
            clearHold();
            if (active.current) window.cancelAnimationFrame(active.current.frame);
            active.current = null;
        };
    }, [movable]);

    function targetAt(area: HTMLElement, x: number, y: number) {
        const hit = document.elementFromPoint(x, y)?.closest<HTMLElement>("[data-device-drop]");
        return hit && area.contains(hit) ? hit.dataset.deviceDrop ?? null : null;
    }

    function startHold(event: PointerEvent<HTMLDivElement>, device: DashboardDevice) {
        if (!event.isPrimary || event.button !== 0 || !movable) return;
        const hit = event.target as HTMLElement;
        if (hit.closest("button:not(.device-open-button), input, a")) return;
        const {currentTarget: card, pointerId: pointer, clientX: x, clientY: y} = event;
        clearHold();
        hold.current = {pointer, x, y, timer: window.setTimeout(() => {
            hold.current = null;
            const area = layout.current;
            if (!area || !card.isConnected) return;
            area.setPointerCapture(pointer);
            const session = {device, pointer, x, y, frame: 0};
            active.current = session;
            suppressClick.current = true;
            setDrag({id: device.id, height: card.getBoundingClientRect().height});
            const scroll = () => {
                if (active.current !== session) return;
                const edge = 56;
                const bottom = window.innerHeight - edge;
                const step = session.y < edge ? -9 : session.y > bottom ? 9 : 0;
                const previousY = window.scrollY;
                if (step) window.scrollBy(0, step);
                const grid = area.querySelector(".device-grid");
                const bounds = grid?.getBoundingClientRect();
                const previousX = grid?.scrollLeft;
                if (grid && bounds && session.y >= bounds.top && session.y <= bounds.bottom) {
                    if (session.x >= bounds.left && session.x < bounds.left + edge) grid.scrollLeft -= 9;
                    if (session.x <= bounds.right && session.x > bounds.right - edge) grid.scrollLeft += 9;
                }
                if (window.scrollY !== previousY || grid?.scrollLeft !== previousX) {
                    setHover(targetAt(area, session.x, session.y));
                }
                session.frame = window.requestAnimationFrame(scroll);
            };
            session.frame = window.requestAnimationFrame(scroll);
        }, 350)};
    }

    function movePointer(event: PointerEvent<HTMLDivElement>) {
        const pending = hold.current;
        if (pending?.pointer === event.pointerId
            && Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > 8) clearHold();
        const session = active.current;
        if (session?.pointer === event.pointerId) {
            session.x = event.clientX;
            session.y = event.clientY;
            setHover(targetAt(event.currentTarget, session.x, session.y));
        }
    }

    function finishPointer(event: PointerEvent<HTMLDivElement>, drop: boolean) {
        if (hold.current?.pointer === event.pointerId) clearHold();
        const session = active.current;
        if (session?.pointer !== event.pointerId) return;
        active.current = null;
        window.cancelAnimationFrame(session.frame);
        setDrag(null);
        setHover(null);
        const target = drop ? targetAt(event.currentTarget, event.clientX, event.clientY) : null;
        if (!target || !onMove) return;
        if (target === "unpin") {
            onMove(session.device, target);
        } else if (target === "unpositioned") {
            if (session.device.row_index !== null || session.device.column_index !== null) onMove(session.device, target);
        } else {
            const [rowOrEdge, lane] = target.split(":");
            if (rowOrEdge === "top" || rowOrEdge === "bottom" || rowOrEdge === "left" || rowOrEdge === "right") {
                onMove(session.device, {edge: rowOrEdge, lane: Number(lane)});
            } else {
                onMove(session.device, {row: Number(rowOrEdge), column: Number(lane)});
            }
        }
    }

    const renderCard = (device: DashboardDevice) => (
        <div key={device.id} className={
            drag?.id === device.id ? "device-layout-card device-layout-card--dragging" : "device-layout-card"
        } onPointerDown={event => startHold(event, device)}>
            <DeviceCard
                device={device}
                busyDeviceId={busyDeviceId}
                onBlock={onBlock}
                onAllow={onAllow}
                onEdit={onEdit}
                canControlWan={canControlWan}
                showThumbnails={showThumbnails}
            />
        </div>
    );

    const gridRows = drag && !deviceGrid.rowCount
        ? [[{rowIndex: 1, columnIndex: 1, device: null}]]
        : deviceGrid.rows;

    const gridColumns = deviceGrid.columnCount || 1;

    function renderEdge(edge: DeviceGridEdge, lane: number, row: number, column: number) {
        const target = edge + ":" + lane;
        return <div key={target} className={hover === target ? "device-grid-edge device-drop-active" : "device-grid-edge"}
            style={{gridRow: row, gridColumn: column}} data-device-drop={target}><DropPlus /></div>;
    }

    return (
        <div ref={layout} className={hover === "unpin" ? "device-layout device-layout--unpin-target" : "device-layout"}
            style={drag ? {"--device-drag-card-height": drag.height + "px"} as CSSProperties : undefined}
            onPointerDownCapture={event => { if (event.isPrimary && !active.current) suppressClick.current = false; }}
            onPointerMove={movePointer}
            onPointerUp={event => finishPointer(event, true)}
            onPointerCancel={event => finishPointer(event, false)}
            onPointerLeave={event => { if (!active.current) finishPointer(event, false); }}
            onLostPointerCapture={event => { if (event.target === event.currentTarget) finishPointer(event, false); }}
            onContextMenu={event => { if (hold.current || active.current) event.preventDefault(); }}
            onClickCapture={event => {
                if (!suppressClick.current || event.detail === 0) return;
                event.preventDefault();
                event.stopPropagation();
                suppressClick.current = false;
            }}>
            {gridRows.length > 0 ? (
                <section className={drag ? "device-grid device-grid--expanding" : "device-grid"}
                    aria-label="Расположение устройств" tabIndex={0}
                    style={{"--device-grid-columns": gridColumns, "--device-grid-rows": gridRows.length} as CSSProperties}>
                    {gridRows.flatMap(row => row.map(cell => {
                        const position = cell.rowIndex + ":" + cell.columnIndex;
                        const location = drag ? {gridRow: cell.rowIndex + 1, gridColumn: cell.columnIndex + 1} : undefined;
                        return <div key={position} className="device-grid-cell" style={location}>
                            {cell.device ? renderCard(cell.device) : (
                                <div className={hover === position ? "empty-device-cell device-drop-active" : "empty-device-cell"}
                                    data-device-drop={position}>{hover === position ? <DropPlus /> : position}</div>
                            )}
                        </div>;
                    }))}
                    {drag && Array.from({length: gridColumns}, (_, i) => [
                        renderEdge("top", i + 1, 1, i + 2),
                        renderEdge("bottom", i + 1, gridRows.length + 2, i + 2),
                    ])}
                    {drag && gridRows.map((_, i) => [
                        renderEdge("left", i + 1, i + 2, 1),
                        renderEdge("right", i + 1, i + 2, gridColumns + 2),
                    ])}
                </section>
            ) : <div className="muted">В аудитории пока нет устройств с заданной позицией в сетке.</div>}

            {(deviceGrid.unpositionedDevices.length > 0 || drag) && (
                <section className={hover === "unpositioned" ? "unpositioned-section device-drop-active" : "unpositioned-section"}
                    data-device-drop="unpositioned">
                    <h3>Устройства без позиции</h3>
                    <div className="unpositioned-grid">
                        {deviceGrid.unpositionedDevices.map(renderCard)}
                        {drag && <div className="device-drop-placeholder"><DropPlus /></div>}
                    </div>
                </section>
            )}
            {children}
        </div>
    );
}
