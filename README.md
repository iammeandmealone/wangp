# Antwan — a website around the WanGP video pipeline, with Oris inside

**What this repo was:** an empty placeholder (`# wangp`, "Headless WanGP CLI and web UI for video scripts").
**What it is now:** a complete website that handles everything around WanGP —
upload a reference video/image → write a prompt → queue the job → run the
WanGP pipeline → show progress live → play/download the recreated video —
every generation runs real WanGP AI models — on a Colab GPU by default, or a local GPU via cli/api.

Upstream WanGP: <https://github.com/deepbeepmeep/WanGP> (Wan 2.1/2.2, LTX,
Hunyuan, MiniMax H3, … video/image/audio models, runs locally from ~4 GB VRAM).

**All-in-Colab quick start:** open [`colab/WanGP_Colab.ipynb`](https://colab.research.google.com/github/iammeandmealone/wangp/blob/arena/133b792d-wangp/colab/WanGP_Colab.ipynb) and run all cells — it starts the WanGP GPU bridge, Ollama (`llama3.1`) for Oris, builds and hosts the full Antwan web app (Cell 9), auto-saves credentials into `/api/credentials`, and prints **`ANTWAN_SITE_URL`**.

---

## ✅ Checked the official WanGP website (2026-12-28)

Official site: **<https://wangp.ai/>** (+ `/features/`, `/worlds/`),
repo: **github.com/deepbeepmeep/WanGP**. Key facts confirmed there and in the
official docs (`docs/MODELS.md`, `docs/SETTINGS.md`, `docs/CLI.md`, `docs/API.md`),
and reflected in this site:

- **Install:** clone this repo → `./run.sh` (sets up everything and starts the app; see Quick start).
  To install upstream WanGP on its own, use its `scripts/install.sh` (Windows: `scripts\install.bat`),
  or Pinokio community scripts, or the experimental **WanGP Manager** (Windows x64).
  Models/checkpoints download **just-in-time** when a workflow first needs them;
  `--offline` blocks downloads. Small models start around **6 GB VRAM** per the
  official FAQ (depends on model/quantization/resolution/frames). Wan2GP is the
  old name for the same project.
- **Official pipeline stages:** preprocess (masks, background removal, pose/depth/flow,
  cropping) → model-aware prompt enhancement → generate (queue, save/resume, headless)
  → postprocess (upscale e.g. SeedVR2/FlashVSR, RIFE frame interpolation, face refine,
  soundtrack remux) → reuse assets/gallery/workspaces. *This site covers
  upload→queue→generate→play/download→reuse-as-input; preprocessing/postprocessing
  options go through the Advanced JSON using the official setting keys.*
- **Verified recreate/edit models** (from official `docs/MODELS.md` “Video editing and
  outpainting”): `bernini` (Bernini-R, video-to-video), `vace_14B` (Wan VACE),
  `minimax_h3_control_pruned`, `minimax_h3_ref2va_pruned`, `viggle_remake_edit`,
  `scail2_14B`, `vace_lynx_14B`, `animate2` — these are the defaults in `/api/models`.
  General: `t2v_2_2`, `i2v_2_2`, `ti2v_2_2`, `ltx2_25_22B_distilled`, `minimax_h3_fl2va_pruned`, `k6_lite_distill`.
  Plus **ours**: `antwan_native_v1` (Antwan Native — from-scratch CPU model, see pipeline table).
- **Verified settings keys** (official `docs/SETTINGS.md`): `video_guide` (+`video_guide2/3`)
  with `video_prompt_type` flags is the **control/recreate** path; `image_start`/`image_end`
  need `image_prompt_type` flags `S`/`E`; `image_refs` for reference images.
  ⚠️ `video_source` is for **continuation** (`image_prompt_type=V`) and post-processing
  edits, *not* general recreate — an early draft of this site guessed this wrong; it is
  fixed and regression-tested in `tests/test_api.py::test_build_settings_uses_official_wangp_keys`.
- **MCP (official):** `python wgp.py --mcp-webui` serves MCP at
  `http://127.0.0.1:8000/mcp`, sharing the same queue/gallery/models as the browser UI.
- **Built-in agent:** Oris (this site's own agent,
  `backend/app/oris.py`) plans/runs generation in the browser — an alternative to
  wiring your own agent via MCP/API.

> ⚠️ **License headline (official FAQ):** WanGP is free to run locally, including for
> internal company use, under the WanGP Community License 2.0 — but **paid hosting,
> SaaS, white-labeling and other restricted commercialization require separate
> permission**, and individual model/third-party licenses still apply. So: use this
> site freely as your own local/private studio; **do not sell a hosted WanGP service
> to the public without getting that permission first.** Read `LICENSE.txt` upstream.

---

## How WanGP's pipeline can be used (what I checked upstream)

WanGP itself is a Gradio app, but it exposes **three programmatic ways** to drive it.
This website wraps the first two; the third is documented for agents/tools:

| Path | How | Pros | Cons |
|---|---|---|---|
| **A. Headless CLI** ✅ used here (`WANGP_MODE=cli`) | `python wgp.py --process settings.json --output-dir ./out --verbose 1` (or a saved queue `.zip`) | Isolated process, easy cancel/timeout, survives website restarts, no import side-effects. `--dry-run` validates a file without generating. | Cold start per job; settings keys are model-specific. |
| **B. Python API** ✅ used here (`WANGP_MODE=api`) | `from shared.api import init; s=init(root=..., output_dir=...); job=s.submit_task(settings, callbacks=...); job.result()` | Structured callbacks (`on_status`/`on_progress`), `get_default_settings(model)`, `get_model_schema()` discovery, cancel via `job.cancel()`. | Runs in your process — version coupling, must not also run the Gradio UI. |
| **C. MCP server** (alternative) | `python wgp.py --mcp --mcp-transport streamable-http --mcp-port 8000 --mcp-api-version 2.1` | Great for LLM agents (Claude etc.) calling generation as tools. | Extra protocol/dependency for a normal website; async needs `--mcp-async`. |
| **Colab GPU bridge** ✅ (`WANGP_MODE=colab`) | A bridge (`colab/wangp_colab_bridge.py`) runs WanGP's CLI inside a Google Colab GPU runtime; this site submits settings+files, polls, and downloads outputs over HTTP | Real AI models on a rented/free Colab GPU without owning one; runtime itself can be started in the Colab UI, via the official Colab CLI, or provisioned via the official Colab API/MCP | You supply the Google account/OAuth + keep the session alive; tunnel URL changes per run; models re-download per fresh runtime |
| **tela** (`WANGP_MODE=tela`) | The external sfumato-ai/tela binary (`tela render ... -o out.mp4`), MiniMax-H3 first-class; any model_type accepted with an explicit checkpoint (upstream tela only ships H3 weights) | Weights stream from SSD under a `--vram-budget`, so giant MiniMax-H3 jobs fit in ~3-6 GB VRAM; no Python/PyTorch at runtime | Separate binary + tens of GB of checkpoints to install (`tela pull`), release fatbins skip T4/A100, not yet proven on a real GPU end-to-end (adapter + stub tests only; see `docs/TELA.md`) |
| **Antwan Native** (per-job, `model_type=antwan_native_v1`) | **Our own model, built from scratch in this repo** (`backend/app/native_model.py`): a tiny block-world video model trained in-code on CPU (ridge dynamics fitted at first use on 600 generated clips — no weights file, no GPU, deterministic per prompt/seed). Selected in Create like any model; honest v1 scope: one soft block bouncing in a 16×16 world, colorized and upscaled. Every other model above belongs to its maker and runs via WanGP/tela. |
| — Gradio UI directly | `python wgp.py --listen --server-port 7860` | Zero code. | It's a desktop tool UI, not a product site: no per-user jobs API, upload/queue handling is manual. Fine for local use, wrong thing to build a business site on. |

**Recommendation:** A (CLI) for a deployed website — each job is a subprocess
you can timeout/kill, and WanGP upgrades don't break your imports. Use B when
embedding inside a WanGP plugin or needing progress callbacks. This repo
implements both behind one interface (`backend/app/pipeline.py`), switchable
by env var, with the **Colab GPU bridge** as the default. Low-VRAM MiniMax-H3 via the separate tela engine is implemented as a fourth adapter (`WANGP_MODE=tela`, MiniMax-H3 model ids only) — see `docs/TELA.md` for status and install steps.

### How "recreating a video" maps to WanGP settings

Recreate/edit = video-to-video / control-conditioned generation: give the
model the **source video** (motion/structure/camera) + a **prompt** describing
the new look, and optionally a **reference/start image**. In WanGP terms that's
a settings dict like:

```json
{
  "model_type": "vace_14B",
  "prompt": "same motion, rainy neon Tokyo street at night, cinematic",
  "resolution": "1280x720",
  "video_length": 81,
  "num_inference_steps": 30,
  "seed": -1,
  "video_guide": "/abs/path/reference.mp4",
  "video_prompt_type": "V"
}
```

Official key map (docs/SETTINGS.md): recreate/control → `video_guide`
(`video_prompt_type` flags: `V` control, `+` second guide, `*` third);
image→video → `image_start` + `image_prompt_type: "S"` (`"E"`/`image_end` for end
frame); reference images → `image_refs`. (`video_source` = continuation only.)
Flag strings are still **model-specific** — only flags the model declares survive
WanGP's settings migration. Most reliable check for your exact model: generate
once in WanGP's UI → **Export Settings** → copy that JSON shape. This site maps
the modes above in `build_settings()`, merges the UI's "Advanced JSON" last (it
wins), and with `WANGP_MODE=api` also merges `session.get_default_settings(model_type)`.

---

## Architecture

```
Browser (frontend/, React + Ant Design UI + Ant Design X chat — Vite build)
   │  upload ref video/image + prompt + params, poll progress
   ▼
FastAPI backend (backend/app/)
   ├── main.py        REST: POST/GET /api/jobs, cancel, retry, delete, file download
   ├── db.py          SQLite job store (queue, progress, inputs/outputs)
   ├── queue_worker.py  single FIFO worker — one GPU job at a time
   ├── pipeline.py    Cli (wgp.py --process) | Api (shared.api) | Colab (bridge) adapters
   └── oris.py        🤖 Oris (our own agent): sessions, model/template tools, planner → jobs above
   models_catalog.py  verified WanGP model ids shared by API + Oris
   │
   ▼  data/uploads/<job>/…   data/outputs/<job>/…
WanGP checkout (WANGP_ROOT, defaults to ./WanGP) — downloaded locally so the
website can work against the real thing: cli/api generation, plus dry-run
validation of job settings (see "Downloaded WanGP checkout" panel in the UI)
```

Everything the site handles for you: file-type/size validation, per-job upload
& output folders, a GPU job queue with a worker pool (`WANGP_WORKERS`, default 1 = serial because WanGP cannot run 2 generations on one
GPU at once; raise to 2–8 only with multi-GPU/ample-VRAM/api hardware — the Colab bridge still serializes on its side), live progress (parsed from CLI `[step/total]` lines or API
callbacks), cancel, retry (re-copies inputs), delete, streaming downloads,
optional `X-API-Key` auth, and a health banner showing which pipeline is live.
Pipeline hardening: CLI stdout is read on a thread, so cancel/timeout fire even
if WanGP goes silent, and CLI failures carry WanGP's last output in the job
error; Colab polling tolerates transient tunnel blips (6 retries) before
failing; `WANGP_TIMEOUT_SECONDS` optionally bounds cli/colab/api runs (0 = none); api mode polls `SessionJob.result(timeout=…)` so cancel/timeout work there too, understands WanGP's `StreamMessage`/`ProgressUpdate` callbacks, and surfaces `GenerationError` messages in the job error. The Colab bridge itself bounds runs with `BRIDGE_JOB_TIMEOUT_SECONDS`, always reaps cancelled processes, compares tokens in constant time, and sweeps finished job dirs after `BRIDGE_RETENTION_SECONDS` (default 1h).
The notebook steps also exist as runnable code — `python colab/colab_runner.py`
(GPU check → clone/install WanGP → tunnel → bridge → READY box; `--detach`
leaves it running in the background, `--no-tunnel` for local/LAN only). `--slow` pauses between steps so you can follow along stage by stage (and check the website as each part comes up). It can also be driven from Python — in a Colab cell, `from colab_runner import run; run(["--detach"])` (Colab Secrets honored), `%run colab/colab_runner.py --detach`, or `python -m colab_runner` (see the runner docstring). Everything the pipeline needs also ships as a single download: `python3 tools/build_pipeline_bundle.py --wangp-root <WanGP checkout>` builds `dist/wangp-pipeline-bundle.zip` (bridge + runner + WanGP + pinned deps, plus model weights with `--include-weights-from DIR`); unzip it on the GPU machine and run `python3 install_pipeline.py` (docs/PIPELINE_BUNDLE.md). Setup's **Install pipeline bundle** button does the download + verify + extract on the server (optional `PIPELINE_BUNDLE_URL` env default) and then shows that same one install command.

### API

| Endpoint | Description |
|---|---|
| `GET /api/health` | `{mode, wangp_root, wangp_found, auth_required, oris:{planner,tools}}` |
| `GET /api/models` | Suggested `model_type` ids (free text in UI) |
| `GET /api/presets` | Custom video model presets (optional `?mode=` filter) |
| `POST /api/jobs` (multipart) | `mode` (`text_to_video`\|`image_to_video`\|`video_recreate`), `prompt`, `negative_prompt`, `model_type`, `resolution`, `video_length`, `num_inference_steps`, `seed`, `settings` (JSON passthrough), `files[]` |
| `GET /api/jobs` / `GET /api/jobs/{id}` | Job list/detail incl. `progress`, `stage`, `status`, `output_names` |
| `POST /api/jobs/{id}/cancel` | Queued → cancelled; running → asks pipeline to stop |
| `POST /api/jobs/{id}/retry` | New queued job with copied inputs |
| `DELETE /api/jobs/{id}` | Removes job + its files (not while running) |
| `GET /api/jobs/{id}/files/{name}` | Play/download an input or output (traversal-safe) |
| `GET /api/jobs/{id}/download-all` | All outputs of a job as one ZIP |
| `GET /api/jobs/stream` | Server-Sent Events live job feed (same public rows as `GET /api/jobs`, pushed on change) |
| `GET /api/gallery/download-all` | Every job output in the gallery as one ZIP (job-prefixed names) |
| `POST /api/gallery/download-selected` | ZIP only the requested outputs (`{items:[{job_id, name}]}`; validated server-side, max 200) |
| `GET /api/wangp` | Downloaded WanGP checkout status (root, found, mode info) |
| `POST /api/wangp/validate` | Dry-run generation settings through the real downloaded WanGP (`--dry-run --offline`): same multipart fields as job creation, no job queued |
| `GET/POST /api/credentials` | Secret-free credential status / save Colab+LLM credentials from the website (key-gated; secrets stored server-side, never returned) |
| `POST /api/credentials/test-colab` | Probe the saved Colab bridge health (no secrets returned) |
| `POST /api/credentials/test-llm` | One tiny request to the configured LLM; reports whether it answered (never returns the key) |
| `POST /api/auth/register` | Create a SaaS account (email + password, min 8 chars; the first account becomes admin; rate-limited per email); returns `{token, user}` |
| `POST /api/auth/login` | Log in (email + password; rate-limited per email); returns `{token, user}` for `Authorization: Bearer …` |
| `GET /api/auth/me` | Current user for the bearer token (401 when signed out) |
| `POST /api/auth/logout` | Stateless logout acknowledgement (client discards its token) |
| `GET /api/billing/plans` | SaaS plan catalog (label, price, daily/concurrent limits) |
| `GET /api/billing/subscription` | Current user's plan, period, limits, and today's usage (401 when signed out) |
| `POST /api/billing/subscribe` | Start a plan (`{plan}`; instant stub activation by default, or — with a provider configured — a pending checkout returning `checkout_url`) |
| `POST /api/billing/cancel` | Cancel at period end (paid plan stays active until then) |
| `POST /api/billing/webhook` | Provider events, HMAC-signed (`X-Billing-Signature: sha256=<hex>`): `payment.succeeded` activates, `payment.failed` drops a pending checkout, `subscription.canceled` cancels at period end (404 while no provider is configured) |
| `POST /api/auth/forgot-password` | Start a password reset (always 200, no account enumeration; emails the link when SMTP is configured) |
| `POST /api/auth/reset-password` | Complete a reset with the single-use token (min 8-char password) |
| `POST /api/auth/verify-email` | Confirm an email with the single-use token from the signup mail (24h) |
| `POST /api/auth/resend-verification` | Resend the verification email (always 200; only unverified accounts are mailed) |
| `POST /api/auth/change-password` | Change password with the current one (revokes other sessions; returns a fresh token) |
| `POST /api/auth/change-email` | Change email with the current password (resets verification; mails the new address) |
| `GET /api/billing/usage-history` | Last N days (default 7, max 90) of per-day job + Oris message counts for the current user |
| `GET /api/admin/users` | Admin: all accounts with plan + today's jobs (admin token or service key) |
| `GET /api/admin/overview` | Admin: instance totals (users, admins, disabled, Pro subscriptions, jobs today) |
| `POST /api/admin/users/{user_id}/plan` | Admin: grant a plan to a user (`{plan}`) |
| `POST /api/admin/users/{user_id}/disable` | Admin: disable an account (login and existing tokens stop working immediately) |
| `POST /api/admin/users/{user_id}/enable` | Admin: re-enable a disabled account |
| `GET /api/admin/audit` | Admin: recent security/account events, newest first (`?limit=` up to 500) |
| `POST /api/jobs/{job_id}/share` | Owner: make a finished job public/private (`{public}`) for showcase links |
| `GET /api/public/jobs` | Public showcase wall: recent shared, finished jobs (no auth) |
| `GET /api/public/jobs/{job_id}` | Public view of one shared job (prompt, friendly model name, output names, poster thumbnail when extracted) |
| `GET /api/public/jobs/{job_id}/files/{filename}` | Public file download for a shared job |
| `GET /robots.txt` | Crawl rules: public pages allowed, studio/API disallowed; points at the sitemap |
| `GET /sitemap.xml` | Live sitemap: `/`, `/offering`, `/showcase`, `/pricing`, and every shared video page |
| `GET /api/pipeline-bundle/status` | Pipeline-bundle install state (idle/running/succeeded/failed) |
| `POST /api/pipeline-bundle/install` | Start single-flight background download+verify+extract of the pipeline bundle (`{url}` override optional) |
| `GET /api/nodes/kinds` | Flow-editor node-kind catalog + block cap |
| `POST /api/nodes/check` | Validate a flow graph (`{blocks}`) without running it |
| `GET/POST /api/nodes/graphs` | List / save flow graphs (per instance) |
| `GET/DELETE /api/nodes/graphs/{id}` | Load / delete one graph |
| `POST /api/nodes/graphs/{id}/run` | Start a graph run → 202 (invalid graph → 422 with check errors) |
| `GET /api/nodes/runs/{id}` | Flow run status + result metadata |
| `GET /api/nodes/runs/{id}/output` | Stream a finished run's still/video (keyed by the unguessable run id) |

Status flow: `queued → running → succeeded | failed | cancelled`.
A crash mid-run re-queues `running` jobs on startup.

## 🤖 Oris — Antwan's model (our own agent)

**Oris** is this site's own conversational agent (`backend/app/oris.py`, chat
panel at the bottom of the site): an independent implementation that works
*on the WanGP models* through an everyday loop — discover a model → check
it → generate → inspect — via this site's queue + pipeline adapters
(cli/api/colab), MIT-licensed:

```
your message (+ 📎 attach a video/image)
  → Oris thinks with the configured LLM and calls whitelisted tools step by step
  → executes whitelisted tools, shows the full trace
  → generation goes into the normal Jobs queue; ask "check latest job" in chat
```

Tools (whitelist — an LLM can *only* pick these and fill their params; no shell,
no arbitrary Python, no arbitrary file paths):
`list_models` · `model_info` (catalog; live WanGP schema/defaults/availability in
api mode) · `plan_shots` · `build_settings` (preview official settings) ·
`generate_video` (text/image-to-video, **recreate** with attached video) ·
`generate_series` · `check_job` · `list_jobs` ·
`list_templates` · `set_default_template` / `clear_default_template` (remember a default template per chat) ·
`remember_memory` / `recall_memory` / `forget_memory` (studio-wide memory across all chats).
Spoken model names steer generation (“use VACE…”, “with LTX…”, “which models can
recreate?”) via the shared catalog in `models_catalog.py`.
The agent also has **named templates** (`Video Generator`, `Video Generator with Ref.`,
`VACE Edit`, `Image-to-Video`, `Image Generator`...: model + defaults, explicit
requests/templates win), an automatic **preflight** on every generation
(`validate_settings` tool: missing inputs, unknown/mismatched model, distilled
step counts, live caps — warnings ride along on the queued job), an
**`inspect_media`** tool (dimensions/fps/duration/size of a job's output), and
**`regenerate_job`** for a fresh-seed take — review, refine, compare, in chat.
**Media references** work without re-uploading: “recreate the
**previous video** as neon”, “animate the last image”, “recreate job `<id>`”,
and “use the **frame at 2 seconds** from the last video” (Oris extracts that
frame and uses it as the start image). And Oris can **remember a default
template per chat** (“always use VACE Edit for recreates” → `set_default_template`;
“forget my default template” clears it) — explicit model/template requests
still win. Beyond that, Oris has
**studio-wide memory** for all chats: “remember that I prefer vertical reels”
saves a fact/preference (`remember_memory`, kind-tagged, deduped on repeat),
“what do you remember?” lists them with ids (`recall_memory`), and “forget …”
removes one (`forget_memory`); remembered facts ride into the model wrapper's
context (both the agent-loop and single-shot prompts). Memory lives in the chat flow: taught, used, listed,
and forgotten in conversation — no separate panel or API. Explicit
instructions in the current message always win over memory. Default templates map mode→model
(`text_to_video→ltx2_25_22B_distilled` (8 steps), `image_to_video→i2v_2_2`,
`video_recreate→bernini`) — video only, no image-generation mode; the manual form's
model/resolution/length/steps/seed act as agent defaults, like templates.
Recreate without an attached video returns `needs_input` instead of guessing.

| Oris endpoint | Description |
|---|---|
| `GET /api/oris/tools` | Model identity + workflow, tool defs, named templates, active planner |
| `GET/POST /api/oris/sessions`, `GET/DELETE /api/oris/sessions/{id}` | Saved sessions (persisted in SQLite; former `antwan_*` tables auto-migrate) |
| `POST /api/oris/sessions/{id}/messages` (multipart) | `message`, `context` (JSON defaults), `files[]` attachments → `{user_message, assistant_message, planner, steps[]}` |
| `POST /api/oris/sessions/{id}/series` (multipart) | Simple Series UI: `topic`, `shot_count`, `mode`, … → one queued job per shot (`series_id`, `shot_index`) |
| `GET /api/oris/templates` | Named templates catalog (same data the chat tools use) for UI pickers |
| `POST /api/oris/sessions/{id}/messages/stream` (multipart) | Streaming chat: SSE `thought`/`tool`/`final`/`done` frames live; the result is persisted identically |
| `POST /api/oris/script/check` | Parse + type-check an Oris Script (`{source, profile}`) without running it |
| `POST /api/oris/sessions/{id}/script` | Run an Oris Script in a chat (`{source, profile, context}`; syntax/scope errors → 422 before anything queues) |

`/api/antwan/*` and `/api/agent/*` remain as aliases of every `/api/oris/*` route,
and `app.antwan`/`app.agent` remain import shims of `app.oris`.

**Give Oris a brain (required):** the LLM infra (`backend/app/llm.py`) is one
OpenAI-compatible API shape (`POST {ORIS_LLM_BASE_URL}/chat/completions`) with
a resilient chain — a good primary model (**`gpt-4o`**) → a cheap fast
fallback (**`gpt-4o-mini`**) → Oris tells you the model is unreachable. Per model,
transient failures (network/timeout/429/5xx) are retried with exponential
backoff and each attempt times out cleanly; hard failures (bad key, unknown
model) move straight to the next model. Set a key (env or the website
Credentials panel — same fields) and the chain is used everywhere (planner,
`/api/health`, `/api/oris/tools`); `ANTWAN_LLM_*` (the agent's former name)
still works as a fallback for every `ORIS_LLM_*` var.

**How Oris thinks:** with an LLM configured, `handle_message` runs a
Claude-style iterative tool-use loop (`run_agent_loop` in `oris.py`): the
model picks **one** tool, sees the real result, then picks the next step or
finishes — so tools chain on each other's outputs, unknown-tool errors are
recoverable, and `needs_input` results short-circuit into a question instead
of burning turns. If the model never engages, the same wrapper retries once as a single-shot planner. With no model
configured, Oris replies with setup help and plans nothing — the model is the only planner. Agent behaviour is composed OpenCode-style from one registry:
`TOOL_DEFS` generates every prompt-facing tool schema, `MUTATING_TOOLS` /
`READONLY_TOOLS` mark permissions, and `AGENT_PROFILES` bundles allow-lists
(`general` = everything, `media` = the read-only librarian, `creator` =
generation-focused) selectable per chat via the `agent_profile` context key.
Tools compose through `call_tool()` — one registered tool in, result dict out.
The chat endpoint streams (`POST /api/oris/sessions/{id}/messages/stream`):
SSE `data:` frames — `thought` (the model's reasoning for the next call),
`tool` (each completed step), `final` (the reply), `done` (persisted
messages + planner label) — so the Oris tab renders thinking and tool steps
live, with the one-shot endpoint kept as fallback. The same messages are
persisted either way.

```bash
export ORIS_LLM_API_KEY=sk-...   # or OPENAI_API_KEY — that's all it takes: chain defaults to gpt-4o -> gpt-4o-mini
# self-hosted OpenAI-compatible endpoint (Ollama/LM Studio), no key needed:
# export ORIS_LLM_BASE_URL=http://localhost:11434/v1
# export ORIS_LLM_MODEL=llama3.1
# export ORIS_LLM_TIMEOUT_SECONDS=120   # optional; default is auto: 20s for OpenAI, 120s for self-hosted
# export ORIS_LLM_MAX_RETRIES=2
```

**Ollama (local model, no key):** run `ollama pull llama3.1`, then in Setup (or the
env above) set the base URL to `http://localhost:11434/v1` and the model to
`llama3.1`. The gpt-4o-mini fallback is not used on a self-hosted endpoint, since
OpenAI's model names would just 404 there. Setup's **Test LLM** check (`POST
/api/credentials/test-llm`) sends one short request and reports whether the model
answered, or the exact reason it didn't (for example "model not found, try pulling
it first"). `/api/health` shows the same reason as `oris.last_error` after a failure.
This only works when the app can reach the Ollama server: same machine, or the
Colab notebook, which starts Ollama itself.

No key (and no explicit `ORIS_LLM_MODEL`) → Oris cannot think: chat replies explain how to
configure a model (Setup or env) and no tools run. The model understands English and Nigerian
Pidgin — both planner prompts instruct it to interpret Pidgin/casual shorthand and write
generation prompts in plain English. Any LLM/network/parse failure produces a clear
“couldn't reach the model” reply (with the reason) instead of guessing. `/api/health` reports `oris.planner` (`agent` key is an alias).
Not yet (deliberate v1 scope): Python sandbox, web search, scheduler,
image inspection/vision, audio/3D/world tools, external MCP agents.

---

## Run it

**Quick start (any Mac or Linux machine with Python 3.10+, Node.js, and npm):**

```bash
./run.sh          # sets everything up on first run, then starts http://localhost:8000
```

`run.sh` creates the Python environment, installs the packages, builds the web
app, and starts the server. Change the port with `PORT=9000 ./run.sh`. AI
generation uses the default Colab mode: paste the bridge URL and token in
Setup. Docker users can run `docker compose up --build` instead.

### 1. Run locally (without Docker)

```bash
# Frontend (Ant Design UI — React + Vite): build once, backend serves dist/
cd frontend && npm install && npm run build && cd ..

pip install -r backend/requirements.txt
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 8000   # default mode: colab (paste bridge URL/token in Setup)
# open http://localhost:8000
```

Frontend development: run the backend above, then `cd frontend && npm run dev`
(Vite on :5173, hot reload, proxies `/api` → `:8000`). The UI is built with
**Ant Design** (`antd` — Layout/Form/Upload/Progress/Tag/…) and **Ant Design X**
(`@ant-design/x` — `Bubble` chat, `Sender`, `ThoughtChain` tool traces,
`Conversations` sessions, `Prompts` quick actions) for Oris.
The visual design is one system (`frontend/src/theme.tsx` mode +
`frontend/src/main.tsx` AntD tokens + `index.css` CSS variables): a warm
editorial light theme by default (warm paper background, vivid coral-pink
gradient accent actions, hairline borders) with a persisted dark mode (topbar toggle,
defaults to the OS preference) that inverts the same palette — the CSS layer
and AntD tokens mirror each other. Max-width 1320px page, sticky sidebar and
blurred topbar with a compact status pill (Colab GPU · AI / WanGP ready),
consistent `.section-card` panels, dashed full-width media slots,
card-style jobs with hover lift, and plain copy (no emoji clutter); the API
key + JSON passthrough live together under **Advanced**. The WanGP core is in
the UI itself: a pipeline-mode switch + save in the WanGP card (same state as
Credentials — applies to new jobs instantly), **Validate in WanGP** (real
dry-run against the downloaded checkout) beside the Create submit button with
the result inline, and an **Ask Oris** shortcut in the header.
The app is **sectioned, not one long scroll**: a sidebar nav on desktop
and a bottom tab bar on phones (≤900px) switch between six focused pages —
**Oris** (chat + series), **Create** (prompt form + WanGP checkout/pipeline),
**Jobs** (queue, filter/search, playback, downloads), **Gallery** (every
output across jobs, with open/download/reuse), **Flow** (node graphs),
**Setup** (credentials). Page state lives in App state, so switching pages keeps form
and chat contents. On phones it also behaves like an app: sticky compact
header, touch-sized targets, 16px inputs (no iOS focus zoom), safe-area
padding. (A responsive web app — no PWA/install machinery.) The Create form is prompting-first: mode is a tappable segmented
control with a one-line plain-English explainer, the prompt label adapts to
the mode, dedicated slots exist for the i2v start/end images and the recreate
reference video/images (assembled into `files[]` in the order WanGP expects),
required media is checked *before* submit with a friendly message, and the
submit button says what it will do ("Animate image", "Recreate video", …).
Jobs can be filtered by status and searched by prompt/model, and any job's
settings can be loaded back into Create with **Reuse settings** (mode, prompt,
model, resolution, length, steps, seed, advanced JSON — re-attach media if
the mode needs it).

AI generation runs through the Colab GPU bridge (the default), or through `cli`/`api`
on a GPU machine that has WanGP installed. There is no procedural or CPU-only
mode in the product.

Tests:

```bash
pip install -r backend/requirements-dev.txt
python -m pytest tests/ -q
```

### 2. Real mode (your GPU machine)

```bash
# 1) Official install (creates its own isolated env; models download just-in-time):
git clone https://github.com/deepbeepmeep/WanGP
cd WanGP && ./scripts/install.sh            # Windows: scripts\install.bat
#    run its UI once, generate one video, Export Settings for your recreate model

# 2) Point this site at it and choose a pipeline:
export WANGP_MODE=cli                       # or: api
export WANGP_ROOT=/path/to/WanGP
export WANGP_PYTHON=python3                 # interpreter with WanGP deps (its install env!)
# export WANGP_API_KEY=change-me-long-random-string   # recommended if exposed
# export ANTWAN_REQUIRE_AUTH=1             # SaaS core: per-user accounts required on /api
# export ANTWAN_REQUIRE_VERIFIED_EMAIL=1   # optional: block login until the email is verified
# export ANTWAN_ALLOW_REGISTRATION=0       # hosted: close sign-ups (first account still bootstraps)
# export ANTWAN_AUTH_SECRET=long-random-string  # signs user tokens (required in prod when auth is on)
# export WANGP_SMTP_HOST=smtp.example.com WANGP_SMTP_FROM=no-reply@example.com  # password-reset mail
# export ANTWAN_SITE_URL=https://studio.example.com  # public base for reset links

pip install -r backend/requirements.txt
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 8000
```

In the UI: choose **Video Recreate / Edit**, upload the reference video, paste
its exact `model_type` (and any model-specific keys in Advanced JSON), set
resolution/length/steps, **Create job**, then play/download the result.

### 2b. GPU on Colab (`WANGP_MODE=colab`) — no GPU of your own

Google's official Colab API (Nov 2026) can provision runtimes and execute
code headlessly (`CreateRuntime`, MCP `execute_code`, OAuth 2.0 — you enable
`colaboratory.googleapis.com` in your own Google Cloud project), and the
official Colab CLI (`colab new -s wangp --gpu T4` … `colab exec`) does the
same from a terminal. Both need **your** Google credentials, which only you
can supply. Either way, the thing that actually runs WanGP on the GPU is our
bridge inside the runtime — this site speaks the same tiny protocol to it
however the runtime was started:

**Easiest path (no editing, no shell):**

1. Colab GPU runtime → open `colab/WanGP_Colab.ipynb` → **Run all cells**.
   The token is auto-generated unless you set your own in cell 4; re-running
   cells safely replaces the old bridge/tunnel; the last cell verifies
   locally *and* through the public tunnel, then prints one **READY box**
   with exactly the two values to copy.
2. In Antwan: **Setup → Credentials** → paste the bridge URL + token from
   that box → **Save credentials** → **Test Colab bridge** (a passing test
   shows your GPU name and flips the mode to `colab` for you — just Save).
   Values are stored server-side (`data/credentials.json`, owner-only, never
   echoed back) and applied without a restart.
3. Keep the Colab session alive while generating. That's the whole setup.

**Tunnels are Tailscale Funnel only.** The notebook/runner tunnel the bridge
(and optionally Ollama) through **Tailscale Funnel** on the `wangp-colab`
node: add a `TAILSCALE_AUTHKEY` key (🔑 Colab Secrets in the notebook;
`TAILSCALE_AUTHKEY` env or `--tailscale-authkey` in the runner) and enable
Funnel on your tailnet (MagicDNS/HTTPS + the `funnel` node attribute).
The bridge URL is then stable - `https://wangp-colab.<your-tailnet>.ts.net` -
across re-runs, so it never needs re-copying. Funnel listens only on https
ports 443/8443/10000: the bridge uses 443, Ollama 8443 and the in-Colab
hosted site 10000, all on the same hostname. Without a working key/Funnel
the notebook prints NO TUNNEL with the fix; there is intentionally no
other tunnel provider.

**Optional tela in Colab:** notebook cell 7 (or `colab_runner.py --tela`)
installs the tela binary on supported GPUs only (sm_86/sm_89/sm_120 release
fatbins — T4/A100 get a clear skip message) and runs `tela doctor`; weights
are opt-in (`PULL_WEIGHTS = True` / `--tela-pull`, tens of GB). Then set
pipeline mode **tela** in Setup -> Credentials to generate MiniMax-H3 with
it in that runtime. See `docs/TELA.md`.

Env equivalent (same values, for headless/server deployments):

```bash
# In Colab: same notebook steps (or headless via the official Colab CLI:
# `colab new --gpu ...` + `colab exec` — the bridge then listens on port 8001).
# On this site's server:
export WANGP_MODE=colab
export WANGP_COLAB_URL=https://wangp-colab.your-tailnet.ts.net
export WANGP_COLAB_TOKEN=the-token-from-the-notebook
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Saved panel values override env vars field-by-field; env vars remain the
defaults when nothing is saved.

Jobs then generate with real WanGP AI models on the Colab GPU; progress and
downloads flow through the normal Jobs UI. **Limits to expect:** Colab
sessions end (idle/max-duration rules) — a dead bridge shows as an
"unreachable" job error, fix by restarting the notebook and updating
`WANGP_COLAB_URL`; the tunnel URL changes each run; first jobs on a fresh
runtime re-download model weights. Use it interactively within Colab's terms.
Settings compatibility is verified against the real thing:
`tests/test_wangp_dryrun.py` feeds our `build_settings()` output into a real
WanGP checkout's `wgp.py --process … --dry-run` (skipped unless a checkout +
torch are present). Generation itself still needs the GPU runtime — and a
pre-Ampere GPU like T4 is a poor fit (FP16 fallback, likely OOM on bigger
models); L4/A100/H100 tiers are the realistic choice.
Job errors are meant to be diagnosable: `unreachable` = notebook/session
down or stale URL, `HTTP 401` = token mismatch (`WANGP_COLAB_TOKEN` vs the
notebook `TOKEN`), `WanGP was not found` = the clone/install cell didn't
finish. (The public `/bridge/health` endpoint exists for exactly this —
the website preflights it before submitting.)

### 3. Docker / docker-compose

```bash
docker compose up --build        # demo mode on :8000
# GPU host: set WANGP_MODE=cli, mount your WanGP checkout at /opt/WanGP,
# and uncomment the deploy.gpu block in docker-compose.yml (see file comments).
```

---

## 🎬 Single or Series — the simple Oris UI

Oris's panel starts with one switch:

- **🎬 Single video** — chat as before: *“Make a video of…”*, attach a clip for
  recreate, *“Check latest job”*.
- **🎞️ Series (multi-shot)** — a tiny builder: topic → number of shots (2–8) →
  optional consistency style (“same character, same cinematic style”) → optional
  reference attachment → **Generate series**. Oris plans the shots and queues
  **one job per shot, in order**, on the normal serial queue. In Jobs they appear
  grouped as **🎞️ Series — {topic}** with Shot 1…N players/downloads and a done count.
  The main form's Mode/Model/Resolution/Length/Steps act as the series template
  (Recreate series needs the attached reference video).

Series also works purely by chat — *“Make a series of 4 videos about a robot
learning to surf”* → Oris tool `generate_series`. API: `POST /api/oris/sessions/{id}/series`
(multipart: `topic`, `shot_count`, `mode`, `model_type`, `style_prompt`, `resolution`,
`video_length`, `num_inference_steps`, `seed`, `files[]`) → `{series_id, shots:[{shot,prompt,job_id}]}`,
recorded in the chat session. Jobs carry `series_id`/`series_title`/`shot_index`/`shot_count`.

## License — is Oris open source?

- **WanGP itself:** source is public in the WanGP repo, but under the
  **WanGP Community License 2.0** (GitHub SPDX: `NOASSERTION`) — *not* MIT/Apache.
  Plain-English terms: free locally incl. inside a company; modify for own use;
  sell outputs you create (credit WanGP when directly selling an output); **no
  selling/redistributing WanGP itself, white-labeling, embedding in a paid
  product, or paid API/SaaS/hosted access without a separate commercial
  license.** Model weights/third-party code keep their own licenses. (Summary
  only — read upstream `LICENSE.txt`.)
- **This repo (our site + Oris, `backend/app/oris.py`):** **MIT** — see
  `LICENSE`. Our Oris code is ours (written for this repo, no upstream code copied); driving a real WanGP install (`WANGP_MODE=cli|api`)
  means WanGP + the chosen models stay under their own licenses above.

## Going further (not included, by design)

- **Accounts/billing, object storage (S3), Redis queue, multi-GPU workers** —
  swap `db.py`/`queue_worker.py` behind the same interfaces when you outgrow
  one GPU box. Put the backend behind a TLS reverse proxy; never expose
  open mode publicly (always set `WANGP_API_KEY`).
- **Model list** — `/api/models` is a starting point; populate it from
  `session.list_model_metadata(main_output="video", inputs="video")` (API mode; discovery `init()` is best-effort — a failure quietly yields the curated catalog)
  or from your WanGP install's definitions.
- **Trim/extract frames before upload** — add an ffmpeg preprocessing step in
  the worker (extract start frame for i2v, cap length to the model's limit).
- **MCP mode** — if you later want LLM agents to drive generation, start
  WanGP with `--mcp --mcp-transport streamable-http` and call it from a
  `pipeline.py` adapter instead of CLI/API.

## Files

```
backend/app/{main,config,db,pipeline,queue_worker,oris,nodes,credentials,errors,oscript,presets,models_catalog,pipeline_bundle}.py  API, config, SQLite, pipeline adapters, GPU queue, Oris (+script), flow backend, credentials, errors, presets, model catalog, bundle installer  (+ antwan/agent shims)
frontend/src/{main,App,theme}.tsx + index.css                  Ant Design UI (antd + @ant-design/x): job form, live jobs, Oris chat (Vite → dist/)
tests/                                                pytest suite: API/Oris/nodes/pipeline end-to-end (ffmpeg stand-in + real bridge over HTTP) + contract/doc guards
colab/                                             WanGP_Colab.ipynb + wangp_colab_bridge.py (runs inside a Colab GPU runtime)
Dockerfile, docker-compose.yml, .env.example
data/                                                    uploads/, outputs/, wangp.db (git-ignored)
```
