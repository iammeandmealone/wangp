# Pipeline bundle — the whole pipeline as one download

Instead of assembling the GPU pipeline side by hand (clone WanGP, install
its deps, copy the bridge/runner, pin versions, maybe fetch weights), build
**one zip** and install it with one command on the target machine.

## Build the bundle

```bash
# embed a local WanGP checkout (folder containing wgp.py):
python3 tools/build_pipeline_bundle.py --wangp-root ../WanGP

# or: no checkout handy — WanGP is recorded as a single external download
# that the installer fetches (pin a ref other than main with --wangp-ref):
python3 tools/build_pipeline_bundle.py --wangp-ref main

# also embed model weights (tens of GB — only when you ask):
python3 tools/build_pipeline_bundle.py --wangp-root ../WanGP \
    --include-weights-from /path/to/weights-dir   # repeatable per dir
```

Output: `dist/wangp-pipeline-bundle.zip` (gitignored; `--force` overwrites).
On every `v*` release tag, `.github/workflows/release.yml` also builds
`wangp-pipeline-bundle-<tag>.zip` with the upstream WanGP checkout embedded
and attaches it to the GitHub release next to the studio zip.

## What's inside

```
manifest.json            sha256+size of every embedded file, externals,
                         pip requirements, entrypoints, notes
install_pipeline.py      standalone installer (stdlib only)
README-BUNDLE.md         run book for the extracted bundle
requirements-bridge.txt  fastapi/uvicorn/python-multipart, pinned from
                         backend/requirements.txt at build time
colab/                   colab_runner.py, wangp_colab_bridge.py,
                         WanGP_Colab.ipynb, notebook_src.py
WanGP/                   full WanGP checkout (only when --wangp-root given;
                         .git/caches/__pycache__ excluded)
weights/<dir>/           model files (only when --include-weights-from given)
```

## Install on the target machine (one command)

```bash
unzip wangp-pipeline-bundle.zip -d wangp-pipeline && cd wangp-pipeline
python3 install_pipeline.py            # verify → fetch externals → venv
python3 install_pipeline.py --dry-run  # verify + show plan, change nothing
python3 install_pipeline.py --skip-deps --skip-external
```

The installer:

1. **Verifies** every embedded file against `manifest.json` (exit 2 on any
   mismatch — nothing is downloaded or installed from a tampered bundle).
2. **Fetches externals** — normally just the WanGP source zip when it wasn't
   embedded — checksum-verified when the manifest carries a hash, extracted
   safely (top-level folder stripped, no path traversal), skipped when
   already present. Safe to re-run.
3. **Installs deps** into `pipeline-venv/` (bridge requirements, plus
   WanGP's own `requirements.txt` when WanGP is present).

Then run the pipeline from the extracted dir:

```bash
pipeline-venv/bin/python colab/colab_runner.py --detach        # Colab/GPU VM
pipeline-venv/bin/python colab/colab_runner.py --detach --tela --tela-pull
# or locally, Antwan cli mode: set WANGP_ROOT to this bundle's WanGP/
```

## From the studio UI (single button)

Setup → **Pipeline bundle (single download)** card: paste a bundle URL
(or leave it blank to use the server's `PIPELINE_BUNDLE_URL` env) and click
**Install pipeline bundle**. The server then, single-flight in the
background: checks the URL (below), downloads the zip (2 GiB cap), verifies
every file against the bundle manifest *before* extracting, extracts into a
fresh `DATA_DIR/pipeline-bundle.new/`, fetches WanGP too when the bundle
records it as external, and only then swaps the new tree in — a failed
download or a bad checksum leaves the previous install exactly as it was.

### Which URLs the server will fetch

The installer fetches two kinds of URL: the bundle zip itself, and whatever
`manifest.json` lists under `external` (e.g. the WanGP archive). Both are
untrusted input — the manifest lives inside the zip — so both go through the
same policy:

* `http://` and `https://` are allowed. `ftp://`, `data:` and friends are not.
* `file://` URLs, and hosts that resolve to a loopback, private, link-local,
  multicast or reserved address (`127.0.0.1`, `192.168.x`, `169.254.169.254`,
  `*.local`, …), are refused with a message naming
  `PIPELINE_BUNDLE_ALLOW_LOCAL` — unless that env var is `1`. A LAN mirror or a
  bundle already on the box is a real deployment; a cloud metadata endpoint is
  an SSRF, so local access is opt-in, once, by the operator.
* Manifest paths (`dest`, `extract_to`) must resolve inside the bundle
  directory; `../../credentials.json` is refused before anything is written. The card polls status and, on success, shows the
WanGP path plus the one consolidated command to finish the job:

```bash
python3 <bundle_dir>/install_pipeline.py   # deps + venv, on this or the GPU machine
```

Deliberately, the button does **not** pip-install into the server's own
environment — dependency installation stays that explicit command (run it
where the pipeline will actually execute). Endpoints:
`POST /api/pipeline-bundle/install`, `GET /api/pipeline-bundle/status`
(same `X-API-Key` auth as other writes; implementation:
`backend/app/pipeline_bundle.py`).

## Honest limits

- **Weights are embedded only if you point the builder at them.** WanGP
  model weights and tela weights are tens of GB; by default they are fetched
  once after install (WanGP's model manager, or `tela pull` via
  `--tela --tela-pull`) and the bundle README says exactly that. Nothing is
  silently half-bundled.
- **The pip step still talks to PyPI** (that's how Python deps install; the
  bundle pins *which* deps and versions for the bridge, and ships WanGP's
  own requirements). One download = one artifact + one install command, not
  an offline Python environment.
- **The studio app is separate** (its own repo checkout / release zip). The
  bundle is the *pipeline* side — what used to be cloned/installed/copied
  onto the GPU machine by hand.
- The external WanGP zip carries no sha256 in the manifest (upstream
  archives are rebuilt per ref), so that one download is fetched over HTTPS
  from GitHub unverified-by-hash and flagged as such by the installer.

## Tests

`tests/test_pipeline_bundle.py` covers bundle contents/hashes, junk
exclusion, the external-WanGP manifest path, overwrite protection, tamper
detection (exit 2), the offline `file://` single-download install path,
and the release-workflow wiring.
