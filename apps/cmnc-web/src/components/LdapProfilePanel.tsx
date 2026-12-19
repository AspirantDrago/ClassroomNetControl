import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { deleteLdapProfile, extractErrorDetail, getLdapProfile, saveLdapProfile, testLdapProfile, type LdapProfile } from "../api";
import { scrollExpandedSettings } from "../utils/scrollExpandedSettings";
import "./LdapProfilePanel.css";

type Props = {scope: "router" | "classroom"; scopeId: number};

const emptyProfile: LdapProfile = {host: "", port: 636, base_dn: "", bind_user: "", ca_pem: ""};

export function LdapProfilePanel(props: Props) {
    const [opened, setOpened] = useState(false);
    return <details className="ldap-profile-panel" onToggle={event => {
        if (event.currentTarget.open) {
            setOpened(true);
            scrollExpandedSettings(event.currentTarget);
        }
    }}>
        <summary>LDAP / Active Directory</summary>
        {opened && <LdapProfileForm {...props} />}
    </details>;
}

function LdapProfileForm({scope, scopeId}: Props) {
    const [profile, setProfile] = useState(emptyProfile);
    const [source, setSource] = useState<"router" | "classroom" | null>(null);
    const [password, setPassword] = useState("");
    const [busy, setBusy] = useState(true);
    const [loaded, setLoaded] = useState(false);
    const formRef = useRef<HTMLFormElement>(null);

    useLayoutEffect(() => {
        if (loaded && formRef.current) scrollExpandedSettings(formRef.current);
    }, [loaded]);
    const [ownProfile, setOwnProfile] = useState<LdapProfile | null>(null);
    const [notice, setNotice] = useState<{text: string; kind: "success" | "warning" | "error"} | null>(null);
    const feedback = notice && <p className={notice.kind === "error" ? "device-modal-error" : "ldap-profile-" + notice.kind}
        role={notice.kind === "success" ? "status" : "alert"}>{notice.text}</p>;

    useEffect(() => {
        let cancelled = false;
        getLdapProfile(scope, scopeId).then(result => {
            if (cancelled) return;
            setProfile(result.profile ?? emptyProfile);
            setOwnProfile(result.profile);
            setSource(result.source);
            setLoaded(true);
        }).catch(error => {
            if (!cancelled) setNotice({text: extractErrorDetail(error), kind: "error"});
        }).finally(() => {
            if (!cancelled) setBusy(false);
        });
        return () => { cancelled = true; };
    }, [scope, scopeId]);

    const needsPassword = !ownProfile || profile.host.trim().toLowerCase() !== ownProfile.host
        || profile.port !== ownProfile.port || profile.bind_user.trim() !== ownProfile.bind_user
        || profile.ca_pem.trim() !== ownProfile.ca_pem;

    async function save(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setNotice(null);
        try {
            const result = await saveLdapProfile(scope, scopeId, {...profile, password: password || undefined});
            setProfile(result.profile ?? emptyProfile);
            setOwnProfile(result.profile);
            setSource(result.source);
            setPassword("");
            setNotice({text: "Настройки LDAP сохранены.", kind: "success"});
        } catch (error) {
            setNotice({text: extractErrorDetail(error), kind: "error"});
        } finally {
            setBusy(false);
        }
    }

    async function test() {
        setBusy(true);
        setNotice(null);
        try {
            const result = await testLdapProfile(scope, scopeId, {...profile, password: password || undefined});
            setNotice(result.ok ? {text: "Проверка пройдена.", kind: "success"}
                : {text: result.message, kind: result.code.startsWith("dn_") ? "warning" : "error"});
        } catch (error) {
            setNotice({text: extractErrorDetail(error), kind: "error"});
        } finally {
            setBusy(false);
        }
    }

    async function remove() {
        const question = scope === "classroom" ? "Сбросить настройки LDAP аудитории?" : "Удалить настройки LDAP для MikroTik?";
        if (!window.confirm(question)) return;
        setBusy(true);
        setNotice(null);
        try {
            const result = await deleteLdapProfile(scope, scopeId);
            setProfile(emptyProfile);
            setOwnProfile(null);
            setSource(result.source);
            setPassword("");
            setNotice({text: "Настройки LDAP удалены.", kind: "success"});
        } catch (error) {
            setNotice({text: extractErrorDetail(error), kind: "error"});
        } finally {
            setBusy(false);
        }
    }

    return <>
        {!loaded && feedback}
        {busy && !loaded && <p className="muted">Загрузка настроек LDAP…</p>}
        {loaded && <>
            <p className="muted">{scope === "router"
                ? "Этот профиль используется в аудиториях без собственных настроек LDAP."
                : "Собственные настройки аудитории имеют приоритет над настройками MikroTik."}</p>
            <p>{ownProfile ? "Собственный профиль сохранён." : source === "router"
                ? "Используется профиль MikroTik." : "Подключение LDAP не настроено."}</p>
            <form ref={formRef} className="ldap-profile-form" onSubmit={event => void save(event)}>
                <fieldset disabled={busy}>
                    <label>Сервер LDAPS
                        <input required maxLength={253} placeholder="dc.example.org" autoCapitalize="none"
                            value={profile.host} onChange={event => setProfile({...profile, host: event.target.value})} />
                    </label>
                    <label>Порт
                        <input type="number" required min={1} max={65535}
                            value={Number.isNaN(profile.port) ? "" : profile.port}
                            onChange={event => setProfile({...profile, port: event.target.valueAsNumber})} />
                    </label>
                    <label>База поиска (Base DN)
                        <input required maxLength={1024} placeholder="DC=example,DC=org"
                            value={profile.base_dn} onChange={event => setProfile({...profile, base_dn: event.target.value})} />
                    </label>
                    <label>Логин для подключения
                        <input required maxLength={1024} autoComplete="off" placeholder={"cmnc-ldap@example.com или example.com\\cmnc-ldap"}
                            value={profile.bind_user} onChange={event => setProfile({...profile, bind_user: event.target.value})} />
                    </label>
                    <label>Пароль для подключения
                        <input type="password" autoComplete="new-password" maxLength={1024} required={needsPassword}
                            placeholder={needsPassword ? undefined : "Оставьте пустым, чтобы сохранить текущий"}
                            value={password} onChange={event => setPassword(event.target.value)} />
                    </label>
                    <label>Сертификат центра сертификации (PEM)
                        <textarea rows={3} spellCheck={false} maxLength={65536}
                            placeholder="Оставьте пустым, чтобы использовать системное хранилище"
                            value={profile.ca_pem} onChange={event => setProfile({...profile, ca_pem: event.target.value})} />
                    </label>
                </fieldset>
                {feedback}
                <div className="ldap-profile-actions">
                    <button className="secondary-button ldap-profile-test" type="button" disabled={busy}
                        onClick={event => {
                            if (event.currentTarget.form?.reportValidity()) void test();
                        }}>Тест</button>
                    {ownProfile && <button className="danger-button" type="button" disabled={busy}
                        onClick={() => void remove()}>{scope === "classroom" ? "Использовать настройки MikroTik" : "Удалить настройки"}</button>}
                    <button className="primary-button" type="submit" disabled={busy}>Сохранить настройки LDAP</button>
                </div>
            </form>
        </>}
    </>;
}
