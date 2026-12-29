#!/usr/bin/env bash
# Antwan Studio: one command to set up and start the app.
#   ./run.sh              set up anything missing, then start on http://localhost:8000
#   PORT=9000 ./run.sh    use another port
#   WANGP_MODE=live ./run.sh   the no-GPU demo pipeline (procedural video, no AI)
# AI generation defaults to the Colab GPU bridge; paste its URL and token in Setup.
set -euo pipefail

cd "$(dirname "$0")"
PORT="${PORT:-8000}"
export DATA_DIR="${DATA_DIR:-$PWD/data}"

need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing '$1'. Install it, then run ./run.sh again."; exit 1; }; }
need python3
need node
need npm

# 1) Python environment (created once, reused after).
if [ ! -x .venv/bin/python ]; then
  echo "Creating Python environment..."
  python3 -m venv .venv
fi
if ! .venv/bin/python -c "import fastapi, uvicorn" >/dev/null 2>&1 \
   || [ backend/requirements.txt -nt .venv/.deps-ok ]; then
  echo "Installing Python packages..."
  .venv/bin/pip install -q -r backend/requirements.txt
  touch .venv/.deps-ok
fi

# 2) Web app build (rebuilt when the sources change).
if [ ! -f frontend/dist/index.html ] || [ -n "$(find frontend/src frontend/package.json -newer frontend/dist/index.html 2>/dev/null | head -1)" ]; then
  echo "Building the web app..."
  (cd frontend && { [ -d node_modules ] || npm ci --no-audit --no-fund; } && npm run build)
fi

mkdir -p "$DATA_DIR/uploads" "$DATA_DIR/outputs"

echo
echo "Antwan Studio is starting at: http://localhost:${PORT}"
echo "Stop with Ctrl+C."
echo
exec .venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port "$PORT"
