import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from cmnc_ldap_service.profiles import LdapProfiles, router


@asynccontextmanager
async def lifespan(app):
    app.state.ldap_profiles = LdapProfiles(Path(os.environ.get("CMNC_LDAP_DATA_DIR", "/data")))
    yield


app = FastAPI(title="cmnc-ldap-service", lifespan=lifespan, telemetry={"logs": False})
app.include_router(router)


@app.get("/health")
def health():
    return {"service": "cmnc-ldap-service", "status": "ok"}
