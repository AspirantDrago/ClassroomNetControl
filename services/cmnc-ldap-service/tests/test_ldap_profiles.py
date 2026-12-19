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


@pytest.mark.parametrize("base_found", [True, False])
def test_ldap_probe_uses_entered_settings_without_saving(tmp_path, monkeypatch, base_found):
    import ssl
    from unittest.mock import Mock

    from cmnc_ldap_service import profiles as ldap_profiles

    profiles = LdapProfiles(tmp_path)
    connection = Mock()
    connection.bind.return_value = True
    connection.search.return_value = base_found
    connection.entries = [object()] if base_found else []
    bind = Mock(return_value=connection)
    server = Mock()
    tls = Mock()
    monkeypatch.setattr(ldap_profiles, "Connection", bind)
    monkeypatch.setattr(ldap_profiles, "Server", server)
    monkeypatch.setattr(ldap_profiles, "Tls", tls)
    payload = LdapProfileInput(host="dc.example.org", base_dn="DC=example,DC=org",
                               bind_user=r"ITTOP\cmnc", password="probe-fixture")
    if base_found:
        profiles.test("classroom", 9, payload)
    else:
        with pytest.raises(HTTPException, match="База поиска LDAP"):
            profiles.test("classroom", 9, payload)
    assert tls.call_args.kwargs["validate"] == ssl.CERT_REQUIRED
    assert server.call_args.kwargs["use_ssl"] is True
    assert bind.call_args.kwargs["user"] == r"ITTOP\cmnc"
    assert bind.call_args.kwargs["auto_referrals"] is False
    connection.search.assert_called_once()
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
            assert (await client.post(root + "/classroom/9/test", json=payload)).json() == {"ok": True}
            probe.assert_called_once()
            assert probe.call_args.args[:2] == ("classroom", 9)
            assert (await client.delete(root + "/classroom/9")).json() == {"source": "router", "profile": None}
