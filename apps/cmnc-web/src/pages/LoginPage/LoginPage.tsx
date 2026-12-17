import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import "./LoginPage.css";

type LoginPageProps = {
    busy: boolean;
    error: string | null;
    onLogin: (username: string, password: string) => Promise<void>;
};

export function LoginPage(props: LoginPageProps) {
    return (
        <div className="page auth-page">
            <LoginForm {...props} />
        </div>
    );
}

export function WorkstationLoginDialog({ onClose, ...props }: LoginPageProps & { onClose: () => void }) {
    const titleId = useId();
    const dialogRef = useRef<HTMLDialogElement>(null);

    useEffect(() => {
        const dialog = dialogRef.current!;
        dialog.showModal();
        return () => dialog.close();
    }, []);

    function closeDialog() {
        dialogRef.current?.close();
        onClose();
    }

    return (
        <dialog
            ref={dialogRef}
            className="workstation-login-dialog"
            aria-labelledby={titleId}
            onCancel={event => {
                event.preventDefault();
                if (!props.busy) closeDialog();
            }}
        >
            <LoginForm {...props} titleId={titleId} onClose={closeDialog} />
        </dialog>
    );
}

function LoginForm({ busy, error, onLogin, titleId, onClose }: LoginPageProps & {
    titleId?: string;
    onClose?: () => void;
}) {
    const [username, setUsername] = useState("");
    const [password, setPassword] = useState("");

    async function handleSubmit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (busy || !username.trim() || !password) return;

        await onLogin(username, password);
        setPassword("");
    }

    return (
        <form className="login-card" onSubmit={handleSubmit}>
            {onClose ? (
                <h2 id={titleId}>Вход в личную учётную запись</h2>
            ) : (
                <div>
                    <h1>Classroom MikroTik Net Control</h1>
                    <p className="muted">Войдите, чтобы управлять аудиториями.</p>
                </div>
            )}

            {error && <div className="error-box login-error" role="alert">{error}</div>}

            <label>
                Логин
                <input
                    autoFocus={!!onClose}
                    autoComplete="username"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                    required
                    disabled={busy}
                />
            </label>

            <label>
                Пароль
                <input
                    autoComplete="current-password"
                    type="password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    required
                    disabled={busy}
                />
            </label>

            <div className={onClose ? "login-dialog-actions" : "login-page-actions"}>
                {onClose && (
                    <button className="secondary-button" type="button" disabled={busy} onClick={onClose}>
                        Отмена
                    </button>
                )}
                <button className="primary-button" type="submit" disabled={busy || !username.trim() || !password}>
                    {busy ? "Вход..." : "Войти"}
                </button>
            </div>
        </form>
    );
}
