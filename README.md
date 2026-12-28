# WanGP Studio — a website around the WanGP video pipeline

**What this repo was:** an empty placeholder (`# wangp`, "Headless WanGP CLI and web UI for video scripts").
**What it is now:** a complete website that handles everything around WanGP —
upload a reference video/image → write a prompt → queue the job → run the
WanGP pipeline → show progress live → play/download the recreated video —
with a built-in demo mode that runs with no GPU at all.

Upstream WanGP: <https://github.com/deepbeepmeep/WanGP> (Wan 2.1/2.2, LTX,
Hunyuan, MiniMax H3, … video/image/audio models, runs locally from ~4 GB VRAM).

---

## How WanGP's pipeline can be used (what I checked upstream)

WanGP itself is a Gradio app, but it exposes **three programmatic ways** to drive it.
This website wraps the first two; the third is documented for agents/tools:

| Path | How | Pros | Cons |
|---|---|---|---|
| **A. Headless CLI** ✅ used here (`WANGP_MODE=cli`) | `python wgp.py --process settings.json --output-dir ./out --verbose 1` (or a saved queue `.zip`) | Isolated process, easy cancel/timeout, survives website restarts, no import side-effects. `--dry-run` validates a file without generating. | Cold start per job; settings keys are model-specific. |
| **B. Python API** ✅ used here (`WANGP_MODE=api`) | `from shared.api import init; s=init(root=..., output_dir=...); job=s.submit_task(settings, callbacks=...); job.result()` | Structured callbacks (`on_status`/`on_progress`), `get_default_settings(model)`, `get_model_schema()` discovery, cancel via `job.cancel()`. | Runs in your process — version coupling, must not also run the Gradio UI. |
| **C. MCP server** (alternative) | `python wgp.py --mcp --mcp-transport streamable-http --mcp-port 8000 --mcp-api-version 2.1` | Great for LLM agents (Claude etc.) calling generation as tools. | Extra protocol/dependency for a normal website; async needs `--mcp-async`. |
| — Gradio UI directly | `python wgp.py --listen --server-port 7860` | Zero code. | It's a desktop tool UI, not a product site: no per-user jobs API, upload/queue handling is manual. Fine for local use, wrong thing to build a business site on. |

**Recommendation:** A (CLI) for a deployed website — each job is a subprocess
you can timeout/kill, and WanGP upgrades don't break your imports. Use B when
embedding inside a WanGP plugin or needing progress callbacks. This repo
implements both behind one interface (`backend/app/pipeline.py`), switchable
by env var, plus `fake` for demos/CI.

### How "recreating a video" maps to WanGP settings

Recreate/edit = video-to-video / control-conditioned generation: give the
model the **source video** (motion/structure/camera) + a **prompt** describing
the new look, and optionally a **reference/start image**. In WanGP terms that's
a settings dict like:

```json
{
  "model_type": "<exact id from your WanGP install>",
  "prompt": "same motion, rainy neon Tokyo street at night, cinematic",
  "resolution": "1280x720",
  "video_length": 81,
  "num_inference_steps": 30,
  "seed": -1,
  "video_source": "/abs/path/reference.mp4"
}
```

⚠️ Media key names (`video_source` vs `video`, `image_start`, …) **differ per
model**. The reliable way to get them right for *your* model: generate once in
WanGP's UI → **Export Settings** → copy that JSON shape. This site does exactly
that: the UI's four common fields are mapped in `build_settings()`, and the
"Advanced JSON" box is merged last so any model-specific keys win.
With `WANGP_MODE=api` the site also merges `session.get_default_settings(model_type)`.

---

## Architecture

```
Browser (frontend/, vanilla JS — no build step)
   │  upload ref video/image + prompt + params, poll progress
   ▼
FastAPI backend (backend/app/)
   ├── main.py        REST: POST/GET /api/jobs, cancel, retry, delete, file download
   ├── db.py          SQLite job store (queue, progress, inputs/outputs)
   ├── queue_worker.py  single FIFO worker — one GPU job at a time
   └── pipeline.py    Fake | Cli (wgp.py --process) | Api (shared.api) adapters
   │
   ▼  data/uploads/<job>/…   data/outputs/<job>/…
WanGP checkout (WANGP_ROOT) — only needed for cli/api modes
```

Everything the site handles for you: file-type/size validation, per-job upload
& output folders, a serial GPU queue (WanGP cannot run 2 generations on one
GPU at once), live progress (parsed from CLI `[step/total]` lines or API
callbacks), cancel, retry (re-copies inputs), delete, streaming downloads,
optional `X-API-Key` auth, and a health banner showing which pipeline is live.

### API

| Endpoint | Description |
|---|---|
| `GET /api/health` | `{mode, wangp_root, wangp_found, auth_required}` |
| `GET /api/models` | Suggested `model_type` ids (free text in UI) |
| `POST /api/jobs` (multipart) | `mode` (`text_to_video`\|`image_to_video`\|`video_recreate`), `prompt`, `negative_prompt`, `model_type`, `resolution`, `video_length`, `num_inference_steps`, `seed`, `settings` (JSON passthrough), `files[]` |
| `GET /api/jobs` / `GET /api/jobs/{id}` | Job list/detail incl. `progress`, `stage`, `status`, `output_names` |
| `POST /api/jobs/{id}/cancel` | Queued → cancelled; running → asks pipeline to stop |
| `POST /api/jobs/{id}/retry` | New queued job with copied inputs |
| `DELETE /api/jobs/{id}` | Removes job + its files (not while running) |
| `GET /api/jobs/{id}/files/{name}` | Play/download an input or output (traversal-safe) |

Status flow: `queued → running → succeeded | failed | cancelled`.
A crash mid-run re-queues `running` jobs on startup.

---

## Run it

### 1. Demo mode (no GPU, no WanGP) — works anywhere

```bash
pip install -r backend/requirements.txt
cd backend && WANGP_MODE=fake uvicorn app.main:app --host 0.0.0.0 --port 8000
# open http://localhost:8000
```

Fake mode simulates denoising progress, copies an uploaded reference video as
the "recreated" output, or renders a text GIF for text-only prompts — so the
full upload→queue→progress→player→download flow can be tested. Tests:

```bash
pip install pytest httpx
python -m pytest tests/ -q
```

### 2. Real mode (your GPU machine)

```bash
# 1) Install WanGP per its own README (models download on first run), smoke-test:
git clone https://github.com/deepbeepmeep/WanGP
#    run its UI once, generate one video, Export Settings for your recreate model

# 2) Point this site at it and choose a pipeline:
export WANGP_MODE=cli                       # or: api
export WANGP_ROOT=/path/to/WanGP
export WANGP_PYTHON=python3                 # interpreter with WanGP deps
# export WANGP_API_KEY=change-me-long-random-string   # recommended if exposed

pip install -r backend/requirements.txt
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 8000
```

In the UI: choose **Video Recreate / Edit**, upload the reference video, paste
its exact `model_type` (and any model-specific keys in Advanced JSON), set
resolution/length/steps, **Create job**, then play/download the result.

### 3. Docker / docker-compose

```bash
docker compose up --build        # demo mode on :8000
# GPU host: set WANGP_MODE=cli, mount your WanGP checkout at /opt/WanGP,
# and uncomment the deploy.gpu block in docker-compose.yml (see file comments).
```

---

## Going further (not included, by design)

- **Accounts/billing, object storage (S3), Redis queue, multi-GPU workers** —
  swap `db.py`/`queue_worker.py` behind the same interfaces when you outgrow
  one GPU box. Put the backend behind a TLS reverse proxy; never expose
  `fake`/open mode publicly.
- **Model list** — `/api/models` is a starting point; populate it from
  `session.list_model_metadata(main_output="video", inputs="video")` (API mode)
  or from your WanGP install's definitions.
- **Trim/extract frames before upload** — add an ffmpeg preprocessing step in
  the worker (extract start frame for i2v, cap length to the model's limit).
- **MCP mode** — if you later want LLM agents to drive generation, start
  WanGP with `--mcp --mcp-transport streamable-http` and call it from a
  `pipeline.py` adapter instead of CLI/API.

## Files

```
backend/app/{main,config,db,pipeline,queue_worker}.py   API, config, SQLite, pipeline adapters, GPU queue
frontend/{index.html,styles.css,app.js}                  upload form + live job list/player
tests/test_api.py                                        fake-mode end-to-end tests
Dockerfile, docker-compose.yml, .env.example
data/                                                    uploads/, outputs/, wangp.db (git-ignored)
```
