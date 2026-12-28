# Stage 1: build the Ant Design (React + Vite) frontend
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

# Stage 2: backend serving the built bundle from frontend/dist
FROM python:3.11-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY --from=web /web/dist ./frontend/dist
WORKDIR /app/backend
ENV WANGP_MODE=live DATA_DIR=/app/data
VOLUME ["/app/data"]
# For real generation mount a WanGP checkout and set WANGP_MODE=cli|api, e.g.
# docker run -e WANGP_MODE=cli -e WANGP_ROOT=/opt/WanGP -v /path/to/WanGP:/opt/WanGP:ro -v wangp-data:/app/data -p 8000:8000 ...
# On a GPU host use docker-compose.yml (GPU reservation) instead.
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
