FROM python:3.11-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY frontend ./frontend
WORKDIR /app/backend
ENV WANGP_MODE=fake DATA_DIR=/app/data
VOLUME ["/app/data"]
# For real generation mount a WanGP checkout and set WANGP_MODE=cli|api, e.g.
# docker run -e WANGP_MODE=cli -e WANGP_ROOT=/opt/WanGP -v /path/to/WanGP:/opt/WanGP:ro -v wangp-data:/app/data -p 8000:8000 ...
# On a GPU host use docker-compose.yml (GPU reservation) instead.
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
