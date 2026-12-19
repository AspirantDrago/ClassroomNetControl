import json
import os
import sqlite3
import ssl
from contextlib import suppress
from pathlib import Path

from cmnc_contracts.ldap_profiles import LdapProfileInput, LdapScope
from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Request
from ldap3 import BASE, NONE, Connection, Server, Tls
from ldap3.core.exceptions import (
    LDAPCertificateError,
    LDAPException,
    LDAPInvalidDnError,
    LDAPSocketOpenError,
)
from ldap3.core.results import (
    RESULT_BUSY,
    RESULT_INSUFFICIENT_ACCESS_RIGHTS,
    RESULT_INVALID_CREDENTIALS,
    RESULT_INVALID_DN_SYNTAX,
    RESULT_NO_SUCH_OBJECT,
    RESULT_REFERRAL,
    RESULT_SUCCESS,
    RESULT_TIME_LIMIT_EXCEEDED,
    RESULT_UNAVAILABLE,
)

router = APIRouter()

_PROBE_ERRORS = {
    "connection": "Не удалось подключиться к серверу. Проверьте адрес, порт и доступность LDAPS.",
    "certificate": "Неверный сертификат. Проверьте имя сервера, срок действия и доверие к центру сертификации.",
    "credentials": "Неверный логин или пароль. Проверьте данные учётной записи LDAP.",
    "bind": "Сервер отклонил вход. Проверьте настройки аутентификации LDAP.",
    "dn_missing": "DN не найден. Проверьте путь к базе поиска.",
    "dn_access": "Нет доступа к DN. Проверьте права чтения учётной записи LDAP.",
    "dn_syntax": "Неверный формат DN. Например, DC=example,DC=com.",
    "dn_referral": "DN обслуживается другим сервером LDAP. Укажите сервер, на котором находится база поиска.",
    "unavailable": "Сервер LDAP занят или недоступен. Повторите проверку позже.",
    "timeout": "Сервер LDAP не завершил поиск вовремя. Повторите проверку.",
    "search": "Сервер LDAP не выполнил поиск. Проверьте настройки каталога.",
}


def probe_failure(code):
    return {"ok": False, "code": code, "message": _PROBE_ERRORS[code]}


def is_certificate_error(error):
    if isinstance(error, (ssl.SSLCertVerificationError, LDAPCertificateError)):
        return True
    # ldap3 wraps connection attempts for multiple addresses in an exception history.
    if isinstance(error, LDAPSocketOpenError) and len(error.args) > 1 and isinstance(error.args[1], list):
        return any(is_certificate_error(attempt) for attempt, _address in error.args[1])
    return False


class LdapProfiles:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = directory / "profiles.sqlite3"
        master = directory / "master.key"
        if not self.database.exists():
            try:
                descriptor = os.open(master, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(Fernet.generate_key())
        self.cipher = Fernet(master.read_bytes())
        with sqlite3.connect(self.database) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS ldap_profiles (
                    scope TEXT NOT NULL, scope_id INTEGER NOT NULL,
                    data BLOB NOT NULL, PRIMARY KEY (scope, scope_id)
                )
            """)
        self.database.chmod(0o600)

    def _get(self, db, scope, scope_id):
        row = db.execute("SELECT data FROM ldap_profiles WHERE scope=? AND scope_id=?",
                         (scope, scope_id)).fetchone()
        return json.loads(self.cipher.decrypt(row[0])) if row else None

    def metadata(self, scope, scope_id, router_id=None):
        with sqlite3.connect(self.database) as db:
            db.execute("BEGIN")
            profile = self._get(db, scope, scope_id)
            source = scope if profile is not None else None
            if source is None and scope == "classroom" and router_id is not None:
                inherited = db.execute("SELECT 1 FROM ldap_profiles WHERE scope='router' AND scope_id=?",
                                       (router_id,)).fetchone()
                if inherited:
                    source = "router"
        if profile is not None:
            profile.pop("password")
        return {"profile": profile, "source": source}

    def _prepare(self, db, scope, scope_id, payload):
        profile = payload.wire()
        if profile["password"] and len(profile["password"]) > 1024:
            raise HTTPException(422, "Пароль LDAP длиннее 1024 символов")
        profile["ca_pem"] = profile["ca_pem"].strip()
        if profile["ca_pem"]:
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=profile["ca_pem"])
            except (ssl.SSLError, ValueError) as exc:
                raise HTTPException(422, "Укажите сертификат центра сертификации в формате PEM") from exc
        if not profile["password"]:
            previous = self._get(db, scope, scope_id)
            if previous is None or any(previous[field] != profile[field] for field in ("host", "port", "bind_user", "ca_pem")):
                raise HTTPException(422, "Введите пароль LDAP для этого подключения")
            profile["password"] = previous["password"]
        return profile

    def save(self, scope, scope_id, payload):
        with sqlite3.connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            profile = self._prepare(db, scope, scope_id, payload)
            encrypted = self.cipher.encrypt(json.dumps(profile).encode())
            db.execute("""
                INSERT INTO ldap_profiles VALUES (?, ?, ?)
                ON CONFLICT(scope, scope_id) DO UPDATE SET data=excluded.data
            """, (scope, scope_id, encrypted))

    def test(self, scope, scope_id, payload):
        with sqlite3.connect(self.database) as db:
            profile = self._prepare(db, scope, scope_id, payload)
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_data=profile["ca_pem"] or None)
        server = Server(profile["host"], port=profile["port"], use_ssl=True, tls=tls,
                        get_info=NONE, connect_timeout=5)
        connection = Connection(server, user=profile["bind_user"], password=profile["password"],
                                read_only=True, auto_referrals=False, receive_timeout=5)
        try:
            if not connection.bind():
                result = (connection.result or {}).get("result")
                if result in {RESULT_BUSY, RESULT_UNAVAILABLE}:
                    return probe_failure("unavailable")
                return probe_failure("credentials" if result == RESULT_INVALID_CREDENTIALS else "bind")
            try:
                found = connection.search(profile["base_dn"], "(objectClass=*)", search_scope=BASE,
                                          attributes=["1.1"], size_limit=1, time_limit=5)
            except LDAPInvalidDnError:
                return probe_failure("dn_syntax")
            if found and connection.entries:
                return {"ok": True}
            code = {
                RESULT_SUCCESS: "dn_missing",
                RESULT_NO_SUCH_OBJECT: "dn_missing",
                RESULT_INSUFFICIENT_ACCESS_RIGHTS: "dn_access",
                RESULT_INVALID_DN_SYNTAX: "dn_syntax",
                RESULT_REFERRAL: "dn_referral",
                RESULT_BUSY: "unavailable",
                RESULT_UNAVAILABLE: "unavailable",
                RESULT_TIME_LIMIT_EXCEEDED: "timeout",
            }.get((connection.result or {}).get("result"), "search")
            return probe_failure(code)
        except (LDAPException, OSError) as exc:
            return probe_failure("certificate" if is_certificate_error(exc) else "connection")
        finally:
            with suppress(LDAPException, OSError):
                connection.unbind()

    def delete(self, scope, scope_id):
        with sqlite3.connect(self.database) as db:
            db.execute("DELETE FROM ldap_profiles WHERE scope=? AND scope_id=?", (scope, scope_id))


@router.get("/internal/ldap/profiles/{scope}/{scope_id}")
def get_profile(scope: LdapScope, scope_id: int, request: Request, router_id: int | None = None):
    return request.app.state.ldap_profiles.metadata(scope, scope_id, router_id)


@router.put("/internal/ldap/profiles/{scope}/{scope_id}")
def save_profile(scope: LdapScope, scope_id: int, payload: LdapProfileInput, request: Request):
    profiles = request.app.state.ldap_profiles
    profiles.save(scope, scope_id, payload)
    return profiles.metadata(scope, scope_id)


@router.post("/internal/ldap/profiles/{scope}/{scope_id}/test")
def test_profile(scope: LdapScope, scope_id: int, payload: LdapProfileInput, request: Request):
    return request.app.state.ldap_profiles.test(scope, scope_id, payload)


@router.delete("/internal/ldap/profiles/{scope}/{scope_id}")
def delete_profile(scope: LdapScope, scope_id: int, request: Request, router_id: int | None = None):
    profiles = request.app.state.ldap_profiles
    profiles.delete(scope, scope_id)
    return profiles.metadata(scope, scope_id, router_id)
