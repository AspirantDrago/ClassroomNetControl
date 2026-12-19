FROM python:3.15.3-slim

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
COPY libs/cmnc-contracts ./libs/cmnc-contracts
COPY services/cmnc-ldap-service ./services/cmnc-ldap-service
RUN uv sync --frozen --package cmnc-ldap-service --no-dev
EXPOSE 8009
CMD ["uvicorn", "cmnc_ldap_service.main:app", "--host", "0.0.0.0", "--port", "8009"]
