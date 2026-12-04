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
COPY services/cmnc-maintenance-service ./services/cmnc-maintenance-service

RUN uv sync --frozen --package cmnc-maintenance-service --no-dev

EXPOSE 8004

CMD ["uvicorn", "cmnc_maintenance_service.main:app", "--host", "0.0.0.0", "--port", "8004"]
