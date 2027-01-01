# Contributing

Thanks for working on Antwan Studio. This page covers how to set up, check,
and submit a change. For what the product does, see the [README](README.md);
for deployment, see [docs/DEPLOY.md](docs/DEPLOY.md).

## Set up

You need Python 3.10 or newer, and Node.js with npm (CI uses Node 22).

```bash
./run.sh            # creates .venv, installs the backend, builds the web app, starts on :8000
```

For development without the packaged start-up:

```bash
python3 -m venv .venv && .venv/bin/pip install -c backend/constraints.txt -r backend/requirements-dev.txt
cd frontend && npm ci && cd ..
```

## Run the checks

Run these before you open a pull request. CI runs the same checks.

| Check | Command | What it covers |
| --- | --- | --- |
| Backend tests | `python -m pytest tests/ -q` | API, queue, pipeline, credentials, docs and contract guards |
| Frontend typecheck and build | `cd frontend && npm run build` | Runs `tsc --noEmit`, then builds `frontend/dist` |
| Browser smoke | `cd e2e && npm ci && BASE_URL=http://localhost:8000 npm test` | Loads the running app in headless Chromium |
| Notebook drift | `python tools/build_notebook.py --check` | `colab/WanGP_Colab.ipynb` matches its source |

Notes:

- The backend tests use their own temporary data directory. They never read
  or change your `data/` folder.
- The frontend-serving tests need `frontend/dist`. Run `npm run build` first,
  or those tests are skipped.
- The browser smoke needs a running studio (`./run.sh`). Submitting real jobs
  (`JOBS=1`) needs a GPU bridge, so CI does not run it.

## Where things live

- `backend/app/` — the FastAPI app. `main.py` holds the routes, `db.py` the
  SQLite job store, `access.py` the access-key gate, and `pipeline.py` the
  generation adapters.
- `frontend/src/` — the React studio (Vite + TypeScript).
- `colab/notebook_src.py` — the source of the Colab notebook. Edit this file,
  then run `python tools/build_notebook.py`. Do not hand-edit the `.ipynb`.
- `tests/` — pytest suite. `tests/conftest.py` sets up the shared test setup.
- `docs/` — topic guides. Keep the README's API tables in sync with the
  routes; `tests/test_docs.py` fails when a route is undocumented.

## Style

- Python: `ruff` and `ruff-format`. Install the pre-commit hooks with
  `pip install pre-commit && pre-commit install` so they run on each commit.
- TypeScript: the `tsc` check in `npm run build` must pass. Do not add
  `@ts-ignore` to get around a real type error.
- Keep changes focused. A bug fix does not need surrounding cleanup.
- Add a test for each behavior change. Prefer one test that covers a group of
  cases over one test per case.

## Pull requests

1. Branch from `main`. Keep one topic per pull request.
2. Describe what changed and why, and list what you tested and what you
   could not test.
3. Call out behavior changes for existing users, such as new authentication
   requirements or changed API responses.
4. Wait for CI. The Python 3.10 backend leg is currently non-blocking; see the
   CI workflow for the current status.
