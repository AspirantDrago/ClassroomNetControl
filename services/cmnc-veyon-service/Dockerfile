FROM python:3.15.2-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
ENV PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
COPY libs/cmnc-contracts ./libs/cmnc-contracts
COPY services/cmnc-veyon-service ./services/cmnc-veyon-service
RUN uv sync --frozen --package cmnc-veyon-service --no-dev
EXPOSE 8008
CMD ["uvicorn", "cmnc_veyon_service.main:app", "--host", "0.0.0.0", "--port", "8008"]
