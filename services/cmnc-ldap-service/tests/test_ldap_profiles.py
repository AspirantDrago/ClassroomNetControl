import sqlite3

import pytest
from cmnc_contracts.ldap_profiles import LdapProfileInput
from cmnc_ldap_service.profiles import LdapProfiles
from fastapi import HTTPException


def test_ldap_profiles_are_independent_and_classroom_overrides_router(tmp_path):
    profiles = LdapProfiles(tmp_path)
    default = {"host": "dc.example.org", "base_dn": "DC=example,DC=org", "bind_user": "cmnc@example.org"}
    password = "ldap-test-fixture"
    profiles.save("router", 1, LdapProfileInput(**default, password=password))

    assert profiles.metadata("classroom", 9, 1) == {"source": "router", "profile": None}
    assert profiles.metadata("classroom", 9, 2) == {"source": None, "profile": None}
    override = {**default, "host": "lab.example.org"}
    with pytest.raises(HTTPException, match="Введите пароль"):
        profiles.save("classroom", 9, LdapProfileInput(**override))

    profiles.save("classroom", 9, LdapProfileInput(**override, password="lab-fixture"))
    profiles = LdapProfiles(tmp_path)
    result = profiles.metadata("classroom", 9, 1)
    assert result["source"] == "classroom"
    assert result["profile"]["host"] == "lab.example.org"
    assert "password" not in result["profile"]

    updated = {**default, "base_dn": "OU=Students,DC=example,DC=org"}
    profiles.save("router", 1, LdapProfileInput(**updated))
    with pytest.raises(HTTPException, match="Введите пароль"):
        profiles.save("router", 1, LdapProfileInput(**override))
    with pytest.raises(HTTPException, match="сертификат"):
        profiles.save("router", 1, LdapProfileInput(**default, ca_pem="invalid", password=password))

    with sqlite3.connect(profiles.database) as db:
        encrypted = db.execute("SELECT data FROM ldap_profiles WHERE scope='router'").fetchone()[0]
        assert password.encode() not in encrypted
        profile = profiles._get(db, "router", 1)
        assert profile["password"] == password
        assert profile["base_dn"] == updated["base_dn"]

    profiles.delete("classroom", 9)
    assert profiles.metadata("classroom", 9, 1) == {"source": "router", "profile": None}


@pytest.mark.parametrize(("stage", "result", "code"), [
    ("search", 0, None), ("search", 32, "dn_missing"), ("search", 34, "dn_syntax"),
    ("search", 50, "dn_access"), ("search", 10, "dn_referral"), ("search", 3, "timeout"),
    ("search", 51, "unavailable"), ("bind", 49, "credentials"), ("bind", 53, "bind"),
    ("certificate", None, "certificate"), ("connection", None, "connection"),
])
def test_ldap_probe_uses_entered_settings_without_saving(tmp_path, monkeypatch, stage, result, code):
    import ssl
    from unittest.mock import Mock

    from cmnc_ldap_service import profiles as ldap_profiles

    profiles = LdapProfiles(tmp_path)
    connection = Mock()
    connection.bind.return_value = stage != "bind"
    connection.result = {"result": result}
    connection.search.return_value = result == 0
    connection.entries = [object()] if result == 0 else []
    if stage == "certificate":
        from ldap3.core.exceptions import LDAPSocketOpenError

        connection.bind.side_effect = LDAPSocketOpenError(
            "Unable to open socket", [(ssl.SSLCertVerificationError("fixture"), ("192.0.2.1", 636))]
        )
    if stage == "connection":
        connection.bind.side_effect = ConnectionRefusedError()
    bind = Mock(return_value=connection)
    server = Mock()
    tls = Mock()
    monkeypatch.setattr(ldap_profiles, "Connection", bind)
    monkeypatch.setattr(ldap_profiles, "Server", server)
    monkeypatch.setattr(ldap_profiles, "Tls", tls)
    payload = LdapProfileInput(host="dc.example.org", base_dn="DC=example,DC=org",
                               bind_user=r"ITTOP\cmnc", password="probe-fixture")
    response = profiles.test("classroom", 9, payload)
    assert response["ok"] is (code is None)
    if code is not None:
        assert response["code"] == code
        assert response["message"]
    assert tls.call_args.kwargs["validate"] == ssl.CERT_REQUIRED
    assert server.call_args.kwargs["use_ssl"] is True
    assert bind.call_args.kwargs["user"] == r"ITTOP\cmnc"
    assert bind.call_args.kwargs["auto_referrals"] is False
    assert connection.search.call_count == (1 if stage == "search" else 0)
    connection.unbind.assert_called_once()
    assert profiles.metadata("classroom", 9)["profile"] is None


@pytest.mark.asyncio
async def test_gateway_routes_profiles_and_probe_to_standalone_ldap_service(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    import httpx
    from cmnc_api_gateway import main as gateway
    from cmnc_api_gateway.schemas import PrincipalResponse
    from cmnc_contracts.permissions import PERMISSION_CLASSROOMS_MANAGE
    from cmnc_ldap_service.main import app

    monkeypatch.setenv("CMNC_LDAP_DATA_DIR", str(tmp_path))
    principal = PrincipalResponse(principal_type="user", id=1, role="admin",
                                  display_name="Test", classroom_ids=[9], permissions=[PERMISSION_CLASSROOMS_MANAGE])
    monkeypatch.setattr(gateway, "get_current_principal", AsyncMock(return_value=principal))
    monkeypatch.setattr(gateway, "get_router_connection_from_inventory", AsyncMock(return_value={"id": 1}))
    monkeypatch.setattr(gateway, "get_classroom_or_404", AsyncMock(return_value={"id": 9, "router_id": 1}))

    async with app.router.lifespan_context(app):
        probe = Mock()
        monkeypatch.setattr(app.state.ldap_profiles, "test", probe)
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=gateway.settings.ldap_service_url) as internal,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway.app), base_url="http://gateway") as client,
        ):
            monkeypatch.setattr(gateway.ldap_client, "_client", internal)
            root = "/api/admin/ldap/profiles"
            payload = {"host": "dc.example.org", "base_dn": "DC=example,DC=org",
                       "bind_user": "cmnc@example.org", "password": "probe-fixture"}
            assert (await internal.get("/health")).json()["service"] == "cmnc-ldap-service"
            saved = await client.put(root + "/router/1", json=payload)
            assert saved.status_code == 200
            assert "password" not in saved.json()["profile"]
            assert (await client.get(root + "/classroom/9")).json() == {"source": "router", "profile": None}
            override = await client.put(root + "/classroom/9", json={**payload, "host": "lab.example.org"})
            assert override.json()["source"] == "classroom"
            probe.return_value = {"ok": True}
            assert (await client.post(root + "/classroom/9/test", json=payload)).json() == {"ok": True}
            probe.assert_called_once()
            assert probe.call_args.args[:2] == ("classroom", 9)
            probe.return_value = {"ok": False, "code": "dn_access", "message": "Нет доступа к DN."}
            response = await client.post(root + "/classroom/9/test", json=payload)
            assert response.json() == probe.return_value
            assert (await client.delete(root + "/classroom/9")).json() == {"source": "router", "profile": None}
