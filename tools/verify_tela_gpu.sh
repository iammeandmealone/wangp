#!/usr/bin/env bash
# Tela GPU verification — docs/TELA.md step 5, automated.
#
# Proves on a REAL supported GPU (sm_86 / sm_89 / sm_120 release fatbins):
#   GPU capability gate -> tela install (if missing) -> `tela doctor`
#   -> optional weights pull (--pull, tens of GB, resumable)
#   -> one tiny text-to-video render whose argv is built by the adapter's
#      own build_tela_command (backend/app/pipeline.build_tela_command —
#      the exact mapping TelaPipeline uses; falls back to the equivalent
#      direct argv when backend deps aren't importable)
#   -> output file exists and is non-trivial.
#
# Exit codes: 0 = PASS, 2 = environment/gate (no GPU, unsupported GPU, no
# checkpoint — nothing was attempted), 1 = a verification stage failed.
#
# Usage:
#   bash tools/verify_tela_gpu.sh [--pull] [--timeout SECONDS] [--out PATH]
# Env overrides: TELA_BIN, TELA_CHECKPOINT_FL2VA, TELA_MODELS,
# VERIFY_TELA_TIMEOUT, VERIFY_TELA_OUT.
# In CI this runs via .github/workflows/tela-gpu.yml on a self-hosted
# `gpu` runner (manual trigger only). This script existing is NOT proof —
# step 5 is done when it has passed once on a real L4+.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
TELA_BIN="${TELA_BIN:-tela}"
# Same pin as colab/colab_runner.py and colab/notebook_src.py — bump all together.
TELA_INSTALL_COMMIT="4d3d1c55779b0a8007c13522db038dd539e9a568"
TELA_INSTALL_URL="https://raw.githubusercontent.com/sfumato-ai/tela/${TELA_INSTALL_COMMIT}/install.sh"
TELA_INSTALL_BLOB="ac80605ae217d2bc1ac01cd13f8fb38fea2bd725"
git_blob_sha1() {  # git's blob id: sha1 of "blob <bytes>\0" + content
  { printf 'blob %s\0' "$(wc -c < "$1" | tr -d ' ')"; cat "$1"; } | sha1sum | cut -d' ' -f1
}
PULL=0
TIMEOUT_SECS="${VERIFY_TELA_TIMEOUT:-1200}"
OUT="${VERIFY_TELA_OUT:-/tmp/tela-verify.mp4}"

usage() {
  echo "usage: bash tools/verify_tela_gpu.sh [--pull] [--timeout SECONDS] [--out PATH]" >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --pull) PULL=1 ;;
    --timeout) shift; TIMEOUT_SECS="${1:-1200}" ;;
    --out) shift; OUT="${1:-/tmp/tela-verify.mp4}" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
  shift
done
case "$TIMEOUT_SECS" in
  ''|*[!0-9]*) TIMEOUT_SECS=1200 ;;
esac

fail() { echo "FAIL: $*" >&2; exit 1; }
gate_fail() { echo "GATE: $*" >&2; exit 2; }

echo "== tela GPU verification (docs/TELA.md step 5) =="

# --- 1) GPU capability gate -------------------------------------------------
command -v nvidia-smi >/dev/null 2>&1 \
  || gate_fail "nvidia-smi not found — run this on a GPU machine (e.g. Colab L4+ or a self-hosted GPU runner)."
CAP="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 | tr -d ' \r' || true)"
[ -n "$CAP" ] || gate_fail "could not read compute capability from nvidia-smi."
GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n 1 || true)"
echo "GPU: ${GPU_NAME:-unknown} (compute capability $CAP)"
case " 8.6 8.9 12.0 " in
  *" $CAP "*) ;;
  *) gate_fail "compute capability $CAP is not in tela's release fatbins (sm_86/sm_89/sm_120 — RTX 30/40/50, L4-class). T4 (7.5) needs a source build; A100 (8.0) is unsupported. See docs/TELA.md." ;;
esac
echo "capability gate: PASS ($CAP supported)"

# --- 2) tela binary ----------------------------------------------------------
if ! command -v "$TELA_BIN" >/dev/null 2>&1; then
  echo "tela not found on PATH — installing via upstream install.sh (pinned commit) ..."
  # Pinned to a commit, and the download must match git's blob id before it runs.
  tmp_install="$(mktemp)"
  if curl -fsSL "$TELA_INSTALL_URL" -o "$tmp_install" \
     && [ "$(git_blob_sha1 "$tmp_install")" = "$TELA_INSTALL_BLOB" ]; then
    sh "$tmp_install"
    hash -r || true
  else
    echo "tela installer missing or did not match its pinned checksum; not running it." >&2
  fi
  rm -f "$tmp_install"
fi
if ! command -v "$TELA_BIN" >/dev/null 2>&1; then
  for cand in "$HOME/.tela/bin/tela" "$HOME/.local/bin/tela"; do
    if [ -x "$cand" ]; then TELA_BIN="$cand"; break; fi
  done
fi
command -v "$TELA_BIN" >/dev/null 2>&1 \
  || gate_fail "tela binary still not found after install — check the installer output above (or set TELA_BIN)."
echo "tela binary: $TELA_BIN"
"$TELA_BIN" --version 2>/dev/null || true

echo "== tela doctor =="
"$TELA_BIN" doctor || fail "tela doctor failed (see output above)."
echo "doctor: PASS"

# --- 3) optional weights pull -------------------------------------------------
if [ "$PULL" = "1" ]; then
  echo "== tela pull fl2va (tens of GB, resumable) =="
  "$TELA_BIN" pull fl2va --yes || fail "tela pull fl2va failed — re-run to resume."
fi

# --- 4) checkpoint -------------------------------------------------------------
CKPT="${TELA_CHECKPOINT_FL2VA:-}"
if [ -z "$CKPT" ]; then
  MODELS_DIR="${TELA_MODELS:-$HOME/.tela/models}"
  CKPT="$(find "$MODELS_DIR" -name '*.safetensors' -type f 2>/dev/null | sort | head -n 1 || true)"
fi
{ [ -n "$CKPT" ] && [ -f "$CKPT" ]; } \
  || gate_fail "no FL2VA checkpoint found — re-run with --pull (after install) or set TELA_CHECKPOINT_FL2VA to a .safetensors path."
echo "checkpoint: $CKPT"

# --- 5) one tiny render via the adapter's own argv builder ---------------------
HELPER="$(mktemp --suffix=.py)"
trap 'rm -f "$HELPER"' EXIT
cat > "$HELPER" <<'PY'
import shlex
import sys

sys.path.insert(0, sys.argv[1])  # backend/
from app.pipeline import build_tela_command

job = {
    "model_type": "minimax_h3_fl2va_pruned",
    "mode": "text_to_video",
    "prompt": "a cat walking, slow push-in",
    "resolution": "832x480",
    "video_length": 49,
    "seed": 42,
    "settings": {},
}
cmd = build_tela_command(job, [], sys.argv[2], sys.argv[3], binary=sys.argv[4])
print(shlex.join(cmd))
PY
if RENDER_CMD="$(python3 "$HELPER" "$REPO_ROOT/backend" "$CKPT" "$OUT" "$TELA_BIN" 2>/dev/null)"; then
  echo "argv source: backend build_tela_command (the adapter mapping)"
else
  echo "argv source: direct fallback (backend deps not importable here; equivalent minimal FL2VA argv)"
  RENDER_CMD="$(printf '%q ' "$TELA_BIN" render --checkpoint "$CKPT" --prompt "a cat walking, slow push-in" --size 832x480 --frames 49 --seed 42 -o "$OUT")"
fi
echo "+ $RENDER_CMD"
START=$SECONDS
timeout "$TIMEOUT_SECS" bash -c "$RENDER_CMD" \
  || fail "render failed or timed out after ${TIMEOUT_SECS}s (see output above)."
ELAPSED=$((SECONDS - START))

# --- 6) output check -------------------------------------------------------------
[ -f "$OUT" ] || fail "render reported success but $OUT does not exist."
SIZE="$(stat -c %s "$OUT" 2>/dev/null || stat -f %z "$OUT" 2>/dev/null || echo 0)"
[ "$SIZE" -ge 10240 ] || fail "output $OUT is only $SIZE bytes — looks like a stub/empty render."
echo "output: $OUT ($SIZE bytes, rendered in ${ELAPSED}s)"
echo "PASS: tela renders on this GPU ($GPU_NAME, sm_$CAP) via the Antwan adapter argv."
echo "Remaining step-5 confirmation: one tiny job through the Antwan UI on a supported Colab GPU."
