# Deploying Antwan Studio

The studio is one container: the React app is built into the image and served
by the FastAPI backend on port 8000. AI generation runs on a **Colab GPU
bridge** (`WANGP_MODE=colab`), so the host needs no GPU and no WanGP checkout.

## 1. Start the Colab GPU bridge

Open the notebook (`colab/WanGP_Colab.ipynb`), run it, and copy the bridge URL
and token it prints. The studio reaches the GPU through that URL.

## 2. Configure the host

Copy `.env.example` to `.env` on the host and set at least:

| Variable | Required | Purpose |
|---|---|---|
| `WANGP_API_KEY` | **yes** | Shared secret for the studio. The container refuses to start without it. Use a long random string. |
| `WANGP_COLAB_URL` | yes for generation | Bridge URL from the notebook. |
| `WANGP_COLAB_TOKEN` | yes for generation | Bridge token you chose in the notebook. |
| `ORIS_LLM_API_KEY` | no | Oris's brain (with `ORIS_LLM_MODEL`/`ORIS_LLM_BASE_URL`). Without a model configured, chat only replies with setup help — nothing is planned or generated. |
| `WANGP_MIN_FREE_DISK_MB` | no | Refuse new jobs when the data volume has less free space than this (default 1024; `0` disables). |
| `WANGP_CHAT_RATE_LIMIT` | no | Chat messages per minute per studio instance (default 30, `0` = unlimited). Chat can be several LLM round-trips plus GPU jobs each. |
| `WANGP_JOB_RATE_LIMIT` | no | Job creations per minute per studio instance (default 30, `0` = unlimited). Each job holds the GPU for minutes. |
| `WANGP_ALLOW_OPEN` | no | Set to `1` to run without `WANGP_API_KEY` **only** on a private network. |

`WANGP_MODE` defaults to `colab`. The other modes (`cli`, `api`, `tela`) run
WanGP/tela on a GPU host and are not available inside this image — see the
README's mode docs.

## 3. Run it

```sh
docker compose up -d --build
curl -fsS http://localhost:8000/api/health
```

Open `http://<host>:8000`, enter the access key (`WANGP_API_KEY`) on the Setup
page, and confirm the bridge with **Test bridge**.

Any Docker host works (a VPS, Fly.io, Render, Railway). Put it behind a TLS
proxy (Caddy, nginx, or the platform's HTTPS), because the access key travels
in headers. The container trusts `X-Forwarded-*` headers from any proxy, so
only expose port 8000 through that proxy.

## 4. Data

Jobs, Oris chats, saved flows and runs live in the `antwan-data` volume
(`/app/data`). Back it up with the usual Docker volume tools.

## 5. Operating it

**Health.** `curl -fsS http://localhost:8000/api/health` is the probe the image
ships (`HEALTHCHECK`): it answers `200 {"ok": true, ...}` while the app is up,
and needs no key. Adding the key (`-H "X-API-Key: $WANGP_API_KEY"`) returns the
diagnostics a human needs when something is wrong: `queue` (`workers_alive`,
per-status `counts`), `wangp_found`, the LLM planner and its **last error**, and
the `limits` the browser enforces. Counts are per studio instance — pass
`-H "X-Instance-Id: <id>"` to see one workspace, as the UI does.

**Browser headers.** The app sends `X-Content-Type-Options: nosniff`,
`Referrer-Policy: strict-origin-when-cross-origin`, a `Permissions-Policy` that
switches off camera/microphone/geolocation, and a `Content-Security-Policy`:

```
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:;
connect-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'self';
form-action 'self'
```

`'unsafe-inline'` is granted to **styles only** — Ant Design injects `<style>` at
runtime. Scripts are same-origin and the built bundle contains no `eval`/
`new Function` (a test keeps that true, so a dependency bump that needs
`'unsafe-eval'` fails CI instead of quietly breaking the studio). Set
`WANGP_CSP=off` to drop the header, or set it to your own policy to extend it —
but re-run the tests first, they check the build against the default.

There is deliberately **no `frame-ancestors`**: the studio is meant to run inside
embedding previews, and a blanket frame denial breaks them. Set framing and HSTS
at the TLS proxy you already need, where the embedding policy is known — e.g. in
nginx
`add_header Strict-Transport-Security "max-age=31536000" always;` and
`add_header Content-Security-Policy "frame-ancestors 'self'" always;`.

**Logs.** `docker compose logs -f studio` (worker crashes, bridge errors and the
per-job stage/error text also appear in the job card in the UI). The app logs to
stdout; nothing writes a log file, so the platform's log retention is the
history.

**Backups.** All state lives in the `antwan-data` volume (`DATA_DIR`, `/app/data` in the
image): `wangp.db` (SQLite, WAL mode), `uploads/` (source media) and `outputs/`
(rendered files).

`cp data/wangp.db backup.db` is **not** a backup — WAL keeps committed data in a
side file, so a plain copy can restore torn or miss the last minutes of history.
Take a consistent one while the studio keeps running:

```sh
# database only (small, seconds): safe during jobs
python tools/backup.py --data-dir data --out backups/antwan-$(date +%F).tar.gz

# database + uploads + renders (the full restore, the big one)
python tools/backup.py --data-dir data --out backups/full-$(date +%F).tar.gz --with-media
```

It uses SQLite's online backup API, so the snapshot is consistent even with
renderers writing, and it writes to `*.partial` first — an interrupted run never
leaves an archive that looks restorable. In Docker:
`docker compose exec studio python tools/backup.py --data-dir /app/data --out /app/data/backup.tar.gz`
then copy the file out.

If you prefer a volume copy, stop the container first:

```sh
docker compose stop studio
docker run --rm -v antwan-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/antwan-$(date +%F).tar.gz -C /data .
docker compose start studio
```

Restore is the archive unpacked into `DATA_DIR` with the studio stopped. A
DB-only restore is fine too, but the outputs it references must exist or those
job cards disappear (`output_names` lists only files that are still on disk).

**Disk.** Nothing is pruned on a timer: every job keeps its inputs and outputs
until you delete it, so the volume only grows. When free space drops below
`WANGP_MIN_FREE_DISK_MB` (default 1024) the studio refuses *new* work with a
`507` and a message saying how much is free — which is deliberate: the
alternative is a renderer dying mid-encode and a truncated mp4 being served as
if it were finished. `/api/health` reports `disk: {free_mb, min_free_mb, low}`,
so a monitor can alert before anyone sees a 507. Free space by deleting old jobs
in the Gallery (that deletes their files too).

**Upgrade and roll back.** `git pull && docker compose up -d --build`. Schema
migrations run automatically on startup and are additive (new columns/tables,
existing rows preserved), so the previous image can read a database that a newer
image has opened — rolling back is `git checkout <previous commit>` and the same
compose command. Back up first if the DB matters to you.

**Restart semantics.** Jobs left `running` by a crash are put back in the queue
at boot; a job already `succeeded` or `failed` stays as it was. Finished jobs
keep their files until you delete the job (which deletes its files) — nothing is
pruned on a timer, so watch the volume: full disks show up as `failed` jobs with
renderer write errors. Uploads that never became a job are swept at startup.

**Run one process only.** The boot-time requeue assumes a single app process
(`run.sh`, or one container replica). If you scale to several replicas they
share the queue and each one will try to re-run the other's in-flight jobs;
scale the GPU side instead (more bridge capacity), not the studio.

**Budgets.** Chat messages and job creation are rate limited per studio
instance (`WANGP_CHAT_RATE_LIMIT`, `WANGP_JOB_RATE_LIMIT`, 30/min each; `0`
disables). Over budget is a `429` with `Retry-After`, and the request does no
work — no LLM call, no upload written, nothing queued. The counter is in-process
and per-instance, so it resets on restart and is not shared between replicas
(another reason to run one). Raise it for a scripted client, not for a human.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Container exits with `refusing to start without WANGP_API_KEY` | `WANGP_API_KEY` unset in `.env` | Set a long random key, or `WANGP_ALLOW_OPEN=1` on a private network only |
| UI says the key is wrong on every page | Key typed differently, or the TLS proxy strips `X-API-Key` | Re-enter it on Setup; check the proxy forwards custom headers |
| Jobs stay `queued` and `queue.workers_alive` is 0 | The queue thread died (see logs) | Restart the container; the boot requeue rebuilds the queue |
| Jobs fail with "bridge unreachable" / timeouts | Colab notebook restarted, so the bridge URL changed | Copy the new URL/token from the notebook into Setup (or `.env`) |
| `507 not enough space on the studio's disk` | The data volume is under `WANGP_MIN_FREE_DISK_MB` | Delete old jobs (Gallery → delete removes the files), or move `DATA_DIR` to a bigger volume |
| `429 too many chat/job requests` | The per-studio budget is spent | Wait `Retry-After` seconds, or raise `WANGP_CHAT_RATE_LIMIT`/`WANGP_JOB_RATE_LIMIT` (a stuck UI retry loop is the usual cause) |
| Chat replies with setup instructions instead of planning | No `ORIS_LLM_*` model configured | Check `model.last_error` in `/api/health`, then set the key/model |
| Gallery downloads a ZIP, but not everything | The selection exceeds the archive caps (400 files / 8 GiB) | Download in two batches |
| Old renders vanish from the Gallery | Their files were deleted outside the app (or a partial restore) | Restore `data/outputs/` — rows without files are hidden by design |

## Known limits

- The Colab bridge URL changes whenever the notebook restarts. Update
  `WANGP_COLAB_URL` in `.env` (or save it on the Setup page) and restart. A
  reserved tunnel domain removes this step.
- Generations run one at a time on the GPU in queue order (the image
  defaults `WANGP_WORKERS=1`; the Colab bridge serializes regardless).
