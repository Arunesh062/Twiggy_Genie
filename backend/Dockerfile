# Build context: repository root (so both backend/ and Data/ are available).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install locked backend dependencies first for better layer caching.
COPY backend/pyproject.toml backend/uv.lock /app/backend/
RUN uv sync --directory /app/backend --frozen --no-dev --no-install-project

# Copy application code, migrations, and source dataset (no .env — secrets come from host env).
COPY backend /app/backend
COPY Data /app/Data

# Install project package itself (editable not needed in prod).
RUN uv sync --directory /app/backend --frozen --no-dev

WORKDIR /app/backend

ENV PORT=8000
EXPOSE 8000

# --proxy-headers lets Render/Railway TLS proxies forward Host/Scheme properly for /mcp.
CMD ["sh", "-c", "exec /app/backend/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
