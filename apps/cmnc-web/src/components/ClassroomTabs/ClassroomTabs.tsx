import { useEffect, useRef, useState, type PointerEvent } from "react";
import type { Classroom } from "../../api";
import "./ClassroomTabs.css";


type ClassroomTabsProps = {
    classrooms: Classroom[];
    selectedClassroomId: number | null;
    onSelect: (classroomId: number) => void;
    onCreate?: () => void;
    onOpenOverview?: () => void;
    overviewOpen?: boolean;
    onReorder?: (ids: number[]) => void;
};


type DragSlot = {id: number; left: number; top: number; width: number; height: number};

function moveClassroom(classrooms: Classroom[], source: number, target: number) {
    const from = classrooms.findIndex(room => room.id === source);
    const to = classrooms.findIndex(room => room.id === target);
    if (from < 0 || to < 0 || from === to) return classrooms;
    const reordered = [...classrooms];
    const [room] = reordered.splice(from, 1);
    reordered.splice(to, 0, room);
    return reordered;
}

export function ClassroomTabs(props: ClassroomTabsProps) {
    const { classrooms, selectedClassroomId, onSelect, onCreate, onReorder, onOpenOverview, overviewOpen } = props;
    const listRef = useRef<HTMLElement>(null);
    const hold = useRef<{pointer: number; x: number; y: number; timer: number} | null>(null);
    const dragging = useRef<{source: number; pointer: number; slots: DragSlot[]} | null>(null);
    const suppressClick = useRef(false);
    const [drag, setDrag] = useState<{source: number; target: number} | null>(null);
    const visibleClassrooms = drag ? moveClassroom(classrooms, drag.source, drag.target) : classrooms;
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
            const list = listRef.current;
            if (!list || !tab.isConnected) return;
            // Keep the drop positions stable as React moves the tabs between them.
            const bounds = list.getBoundingClientRect();
            const slots = Array.from(list.querySelectorAll<HTMLElement>("[data-classroom-id]"), element => {
                const rect = element.getBoundingClientRect();
                return {id: Number(element.dataset.classroomId), left: rect.left - bounds.left,
                    top: rect.top - bounds.top, width: rect.width, height: rect.height};
            });
            list.setPointerCapture(pointerId);
            dragging.current = {source, pointer: pointerId, slots};
            suppressClick.current = true;
            setDrag({source, target: source});
        }, 350)};
    }

    function targetAt(event: PointerEvent<HTMLElement>, slots: DragSlot[]) {
        const bounds = event.currentTarget.getBoundingClientRect();
        const x = event.clientX - bounds.left;
        const y = event.clientY - bounds.top;
        return slots.find(slot => x >= slot.left - 4 && x < slot.left + slot.width + 4
            && y >= slot.top - 4 && y < slot.top + slot.height + 4)?.id;
    }

    function movePointer(event: PointerEvent<HTMLElement>) {
        const pending = hold.current;
        if (pending?.pointer === event.pointerId
            && Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > 8) {
            window.clearTimeout(pending.timer);
            hold.current = null;
        }
        const active = dragging.current;
        if (active?.pointer !== event.pointerId) return;
        const target = targetAt(event, active.slots);
        if (target !== undefined) {
            setDrag(current => current && current.target !== target ? {...current, target} : current);
        }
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
        const target = drop ? targetAt(event, active.slots) : undefined;
        if (target === undefined || !onReorder) return;
        const reordered = moveClassroom(classrooms, active.source, target);
        if (reordered !== classrooms) onReorder(reordered.map(room => room.id));
    }

    if (classrooms.length <= 1 && !onCreate && !onOpenOverview) return null;

    return (
        <section ref={listRef} className={canReorder ? "classroom-tabs classroom-tabs--reorderable" : "classroom-tabs"}
            onPointerMove={movePointer}
            onPointerUp={event => finishPointer(event, true)}
            onPointerCancel={event => finishPointer(event, false)}
            onPointerLeave={event => { if (!dragging.current) finishPointer(event, false); }}
            onLostPointerCapture={event => { if (event.target === event.currentTarget) finishPointer(event, false); }}
            onContextMenu={event => { if (hold.current || dragging.current) event.preventDefault(); }}>
            {onOpenOverview && <button type="button" className={overviewOpen ? "tab active-tab" : "tab"}
                aria-current={overviewOpen ? "page" : undefined} aria-label="Все устройства" title="Все устройства"
                onClick={onOpenOverview}>
                <svg className="classroom-overview-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                    strokeWidth="3.5" strokeLinecap="round" aria-hidden="true">
                    <path d="M12 3v18M4.2 7.5l15.6 9m0-9-15.6 9" />
                </svg>
            </button>}
            {(visibleClassrooms.length > 1 || onOpenOverview) && visibleClassrooms.map((classroom) => {
                const className = [
                    "tab",
                    !overviewOpen && classroom.id === selectedClassroomId ? "active-tab" : "",
                    classroom.is_service ? "service-tab" : "",
                    drag?.source === classroom.id ? "classroom-tab--dragging" : "",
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
