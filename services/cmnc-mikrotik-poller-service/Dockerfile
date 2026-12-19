FROM python:3.15.3-slim

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./

COPY libs/cmnc-contracts ./libs/cmnc-contracts
COPY services/cmnc-mikrotik-poller-service ./services/cmnc-mikrotik-poller-service

RUN uv sync --frozen --package cmnc-mikrotik-poller-service --no-dev

CMD ["cmnc-mikrotik-poller-service"]
