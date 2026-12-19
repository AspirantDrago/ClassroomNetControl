import httpx
from cmnc_contracts.ldap_profiles import LdapProfileInput, LdapScope
from fastapi import Header, HTTPException, Request

from cmnc_api_gateway import main as gateway


async def check_ldap_admin(scope, scope_id, request, authorization):
    principal = await gateway.get_current_principal(request, authorization)
    gateway.require_permission(principal, gateway.PERMISSION_CLASSROOMS_MANAGE)
    if scope == "classroom":
        return await gateway.get_classroom_or_404(scope_id)
    await gateway.get_router_connection_from_inventory(scope_id)
    return None


async def service_call(method, path, payload=None):
    try:
        return await gateway.ldap_client.request_json(method, path, payload, timeout_seconds=20)
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "LDAP: превышено время ожидания") from exc
    except httpx.HTTPStatusError as exc:
        response = exc.response
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        if response.status_code in {422, 503} and isinstance(detail, str):
            raise HTTPException(response.status_code, detail) from exc
        raise HTTPException(502, "Ошибка сервиса LDAP") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Сервис LDAP недоступен") from exc


def register_ldap_routes(app):
    @app.get("/api/admin/ldap/profiles/{scope}/{scope_id}")
    @app.delete("/api/admin/ldap/profiles/{scope}/{scope_id}")
    async def ldap_profile(scope: LdapScope, scope_id: int, request: Request,
                           authorization: str | None = Header(default=None)):
        classroom = await check_ldap_admin(scope, scope_id, request, authorization)
        path = f"/internal/ldap/profiles/{scope}/{scope_id}"
        if classroom is not None:
            path += f"?router_id={gateway.get_classroom_router_id(classroom)}"
        return await service_call(request.method, path)

    @app.put("/api/admin/ldap/profiles/{scope}/{scope_id}")
    @app.post("/api/admin/ldap/profiles/{scope}/{scope_id}/test")
    async def save_or_test_ldap_profile(scope: LdapScope, scope_id: int, request: Request,
                               authorization: str | None = Header(default=None)):
        await check_ldap_admin(scope, scope_id, request, authorization)
        try:
            payload = LdapProfileInput.model_validate(await request.json())
        except ValueError as exc:
            raise HTTPException(422, "Проверьте сервер, порт, базу поиска и логин LDAP") from exc
        path = f"/internal/ldap/profiles/{scope}/{scope_id}"
        if request.method == "POST":
            path += "/test"
        return await service_call(request.method, path, payload.wire())
