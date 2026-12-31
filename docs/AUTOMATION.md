# Automation

What runs itself today, and where the remaining manual steps are.

## Already automated

| What | Trigger | Where |
|---|---|---|
| Backend tests (`pytest tests/`) | every push/PR + nightly 03:17 UTC | `.github/workflows/ci.yml` (`backend` job) |
| Frontend typecheck + build (`tsc` + `vite build`) | every push/PR + nightly | `ci.yml` (`frontend` job) |
| Built `frontend/dist` shared to the other jobs as an artifact | with the frontend job | `ci.yml` — so the backend job's SPA-serving tests really run instead of skipping |
| Browser smoke (every page loads at phone width, no page errors/5xx) | every push/PR + nightly | `ci.yml` (`e2e` job, starts the studio with a temp `DATA_DIR`) |
| Dependency update PRs (pip, npm ×2, actions; grouped minor+patch) | Mondays | `.github/dependabot.yml` |
| Release: build `dist`, zip it, publish GitHub release with generated notes | push a `v*` tag | `.github/workflows/release.yml` |
| Hosted-site deploy on release (optional) | `v*` tag — only when repo variable `DEPLOY_HOST` is set | `release.yml` `deploy` job: rsyncs `frontend/dist` over SSH (`DEPLOY_SSH_KEY` secret; optional `DEPLOY_RESTART_CMD`); skipped entirely with no target configured |
| Local pre-commit gates (ruff check/format, whitespace/YAML hygiene, fast pytest subset) | `git commit`, only if installed | `.pre-commit-config.yaml` (`pip install pre-commit && pre-commit install`); hooks run on staged files only |
| Tela GPU verification (TELA.md step 5) | manual `workflow_dispatch` only | `.github/workflows/tela-gpu.yml` (self-hosted `gpu` runner) → `tools/verify_tela_gpu.sh` |
| One-command local setup + start | manual `./run.sh` | installs venv/deps, rebuilds the web app only when sources changed |
| Colab runtime assembly (bridge + Tailscale Funnel + optional tela) | manual, one script | `colab/colab_runner.py` (CLI / `python -m` / `from colab_runner import run`; the notebook is the click-along version) |
| Pipeline bundle — the whole GPU pipeline side as ONE download (bridge + runner + WanGP + pinned deps [+ optional weights]) | manual one command; also on `v*` tags | `tools/build_pipeline_bundle.py` → `dist/wangp-pipeline-bundle.zip`; target installs via the bundled `install_pipeline.py` (verify hashes → fetch externals → venv); release workflow embeds upstream WanGP; Setup's one-click button installs it server-side (`backend/app/pipeline_bundle.py`); see `docs/PIPELINE_BUNDLE.md` |
| Multi-worker job execution (`WANGP_WORKERS`, 1–8, default 1 serial) | env at startup | `backend/app/queue_worker.py` thread pool + atomic `db.claim_next_job`; `/api/health` reports `queue.workers`/`workers_alive` and `scheduler_alive` |
| Scheduled flow runs (cron per saved flow; missed slots fire once, overlapping runs skip) | scheduler thread in the studio process (20s tick) | `backend/app/nodes.py` (`tick_schedules`, via `start_run`); set one up in Flow → schedule presets/custom cron |
| Notebook-as-code drift check (`notebook_src.py` is the source; `.ipynb` generated; CI fails on drift, every cell must parse) | every push/PR/nightly (pytest) | `tools/build_notebook.py`, `tests/test_notebook_source.py`; edit `colab/notebook_src.py`, then rebuild |

Notes:

- CI cancels superseded runs (`concurrency: cancel-in-progress`) so stale
  pushes don't queue up.
- The nightly run exists to catch time-based breakage (a dependency that
  changed upstream, expiring fixtures) rather than only code changes.
- The e2e job only does page-load checks — submitting real jobs needs a GPU
  pipeline (Colab bridge), so `JOBS=1`/`FULL=1` in `e2e/smoke.mjs` stay
  manual, run against your own studio.

## Automate next

1. **Run the tela GPU verification once.** The machinery is automated
   (`tools/verify_tela_gpu.sh` + the manual `tela-gpu.yml` workflow on a
   self-hosted `gpu` runner); what remains is one passing run on a real
   L4+ — until then step 5 of `docs/TELA.md` stays open.
