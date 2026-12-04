FROM python:3.15.2-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
COPY libs/cmnc-contracts ./libs/cmnc-contracts
COPY services/cmnc-camera-service ./services/cmnc-camera-service

RUN uv sync --frozen --package cmnc-camera-service --no-dev

EXPOSE 8005

CMD ["uvicorn", "cmnc_camera_service.main:app", "--host", "0.0.0.0", "--port", "8005"]
