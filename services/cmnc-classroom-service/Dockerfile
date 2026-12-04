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
COPY services/cmnc-classroom-service ./services/cmnc-classroom-service

RUN uv sync --frozen --package cmnc-classroom-service --no-dev

EXPOSE 8002

CMD ["sh", "-c", "alembic -c services/cmnc-classroom-service/alembic.ini upgrade head && uvicorn cmnc_classroom_service.statistics_main:app --host 0.0.0.0 --port 8002"]
