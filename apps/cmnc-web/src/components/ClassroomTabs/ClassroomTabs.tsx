import { useEffect, useRef, useState, type PointerEvent } from "react";
import type { Classroom } from "../../api";
import "./ClassroomTabs.css";


type ClassroomTabsProps = {
    classrooms: Classroom[];
    selectedClassroomId: number | null;
    onSelect: (classroomId: number) => void;
    onCreate?: () => void;
    onReorder?: (ids: number[]) => void;
};


export function ClassroomTabs(props: ClassroomTabsProps) {
    const { classrooms, selectedClassroomId, onSelect, onCreate, onReorder } = props;
    const listRef = useRef<HTMLElement>(null);
    const hold = useRef<{pointer: number; x: number; y: number; timer: number} | null>(null);
    const dragging = useRef<{source: number; pointer: number} | null>(null);
    const suppressClick = useRef(false);
    const [drag, setDrag] = useState<{source: number; target: number | null} | null>(null);
    const canReorder = Boolean(onReorder && classrooms.length > 1);

    useEffect(() => {
        const list = listRef.current;
        if (!canReorder || !list) return;
        function preventTouchScroll(event: TouchEvent) {
            if (dragging.current && event.cancelable) event.preventDefault();
        }
        list.addEventListener("touchmove", preventTouchScroll, {passive: false});
        return () => {
            list.removeEventListener("touchmove", preventTouchScroll);
            if (hold.current) window.clearTimeout(hold.current.timer);
            hold.current = null;
        };
    }, [canReorder]);

    function startHold(event: PointerEvent<HTMLButtonElement>, source: number) {
        if (!event.isPrimary || event.button !== 0) return;
        suppressClick.current = false;
        if (!canReorder) return;
        const {currentTarget: tab, pointerId, clientX, clientY} = event;
        hold.current = {pointer: pointerId, x: clientX, y: clientY, timer: window.setTimeout(() => {
            hold.current = null;
            if (!tab.isConnected) return;
            tab.setPointerCapture(pointerId);
            dragging.current = {source, pointer: pointerId};
            suppressClick.current = true;
            setDrag({source, target: source});
        }, 350)};
    }

    function targetAt(event: PointerEvent<HTMLElement>) {
        const tab = document.elementFromPoint(event.clientX, event.clientY)?.closest<HTMLElement>("[data-classroom-id]");
        return tab && listRef.current?.contains(tab) ? Number(tab.dataset.classroomId) : null;
    }

    function movePointer(event: PointerEvent<HTMLElement>) {
        const pending = hold.current;
        if (pending?.pointer === event.pointerId
            && Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > 8) {
            window.clearTimeout(pending.timer);
            hold.current = null;
        }
        if (dragging.current?.pointer !== event.pointerId) return;
        const target = targetAt(event);
        setDrag(current => current && current.target !== target ? {...current, target} : current);
    }

    function finishPointer(event: PointerEvent<HTMLElement>, drop: boolean) {
        if (hold.current?.pointer === event.pointerId) {
            window.clearTimeout(hold.current.timer);
            hold.current = null;
        }
        const active = dragging.current;
        if (active?.pointer !== event.pointerId) return;
        dragging.current = null;
        setDrag(null);
        const target = drop ? targetAt(event) : null;
        if (target === null || target === active.source || !onReorder) return;
        const ids = classrooms.map(room => room.id);
        const from = ids.indexOf(active.source);
        const to = ids.indexOf(target);
        if (from < 0 || to < 0) return;
        ids.splice(from, 1);
        ids.splice(to, 0, active.source);
        onReorder(ids);
    }

    if (classrooms.length <= 1 && !onCreate) return null;

    return (
        <section ref={listRef} className={canReorder ? "classroom-tabs classroom-tabs--reorderable" : "classroom-tabs"}
            onPointerMove={movePointer}
            onPointerUp={event => finishPointer(event, true)}
            onPointerCancel={event => finishPointer(event, false)}
            onPointerLeave={event => { if (!dragging.current) finishPointer(event, false); }}
            onLostPointerCapture={event => finishPointer(event, false)}
            onContextMenu={event => { if (hold.current || dragging.current) event.preventDefault(); }}>
            {classrooms.length > 1 && classrooms.map((classroom) => {
                const className = [
                    "tab",
                    classroom.id === selectedClassroomId ? "active-tab" : "",
                    classroom.is_service ? "service-tab" : "",
                    drag?.source === classroom.id ? "classroom-tab--dragging" : "",
                    drag?.target === classroom.id && drag.source !== classroom.id ? "classroom-tab--drop-target" : "",
                ]
                    .filter(Boolean)
                    .join(" ");

                return (
                    <button
                        key={classroom.id}
                        className={className}
                        type="button"
                        data-classroom-id={classroom.id}
                        onPointerDown={event => startHold(event, classroom.id)}
                        onClick={event => {
                            if (suppressClick.current && event.detail !== 0) return;
                            onSelect(classroom.id);
                        }}
                    >
                        {classroom.is_active ? classroom.name : <s title="Аудитория деактивирована">{classroom.name}</s>}
                    </button>
                );
            })}
            {onCreate && (
                <button type="button" className="tab classroom-add-tab" title="Новая аудитория"
                    aria-label="Новая аудитория" onClick={onCreate}>+</button>
            )}
        </section>
    );
}
