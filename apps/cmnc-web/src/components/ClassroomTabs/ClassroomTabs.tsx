import type { Classroom } from "../../api";
import "./ClassroomTabs.css";


type ClassroomTabsProps = {
    classrooms: Classroom[];
    selectedClassroomId: number | null;
    onSelect: (classroomId: number) => void;
    onCreate?: () => void;
};


export function ClassroomTabs(props: ClassroomTabsProps) {
    const { classrooms, selectedClassroomId, onSelect, onCreate } = props;

    if (classrooms.length <= 1 && !onCreate) return null;

    return (
        <section className="classroom-tabs">
            {classrooms.length > 1 && classrooms.map((classroom) => {
                const className = [
                    "tab",
                    classroom.id === selectedClassroomId ? "active-tab" : "",
                    classroom.is_service ? "service-tab" : "",
                ]
                    .filter(Boolean)
                    .join(" ");

                return (
                    <button
                        key={classroom.id}
                        className={className}
                        onClick={() => onSelect(classroom.id)}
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
