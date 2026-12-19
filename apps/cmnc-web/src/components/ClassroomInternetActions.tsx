import { ClassroomActionGroup } from "./ClassroomActionGroup";

export function ClassroomInternetActions({ classroomName, disabled, onBlock, onAllow }: {
    classroomName: string;
    disabled: boolean;
    onBlock?: () => void;
    onAllow?: () => void;
}) {
    return <ClassroomActionGroup group="internet" classroomName={classroomName} disabled={disabled}>
        {close => <>
            {onBlock && <button className="danger-button" type="button" disabled={disabled}
                onClick={() => { close(); onBlock(); }}>Отключить всем Интернет</button>}
            {onAllow && <button className="success-button" type="button" disabled={disabled}
                onClick={() => { close(); onAllow(); }}>Включить всем Интернет</button>}
        </>}
    </ClassroomActionGroup>;
}
