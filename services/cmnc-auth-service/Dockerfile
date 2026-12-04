FROM python:3.15.2-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./

COPY libs/cmnc-contracts ./libs/cmnc-contracts
COPY services/cmnc-auth-service ./services/cmnc-auth-service

RUN uv sync --frozen --package cmnc-auth-service --no-dev

EXPOSE 8001

CMD ["sh", "-c", "alembic -c services/cmnc-auth-service/alembic.ini upgrade head && uvicorn cmnc_auth_service.main:app --host 0.0.0.0 --port 8001"]
