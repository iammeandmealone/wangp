# syntax=docker/dockerfile:1
# Antwan Studio: the React studio built once, served by the FastAPI backend.
# AI generation runs on a Colab GPU bridge (WANGP_MODE=colab), so this image
# needs no GPU and no WanGP checkout.

# Stage 1: build the frontend
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

# Stage 2: runtime
FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WANGP_MODE=colab \
    DATA_DIR=/app/data \
    PORT=8000
WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
COPY backend/constraints.txt ./constraints.txt
RUN pip install -c constraints.txt -r requirements.txt

COPY backend ./backend
COPY deploy ./deploy
COPY --from=web /web/dist ./frontend/dist

# Non-root runtime user; only the data folder is writable.
RUN useradd --system --uid 10001 --home-dir /app antwan \
 && mkdir -p /app/data \
 && chown -R antwan:antwan /app/data \
 && chmod 0755 /app/deploy/entrypoint.sh

USER antwan
VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'), timeout=4)" || exit 1

WORKDIR /app/backend
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
