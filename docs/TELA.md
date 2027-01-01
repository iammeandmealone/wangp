# tela (low-VRAM MiniMax-H3 engine) — research notes

Context: a viral post showed AI video generation in at
https://x.com/crazyMLguy/status/2137368492521480321 (8 s, 736×1312,
192 frames, 2.82 GiB peak VRAM at a 3 GB budget vs 75.9 s at full
24 GB on an RTX 4090). This document records what tela actually is,
whether Antwan/WanGP can use it, and what a real integration takes.
**Status: the adapter (step 3 below), its stub tests (step 4), and the
opt-in install steps (1-2: notebook cell 7, runner `--tela`/`--tela-pull`)
are implemented.** The adapter accepts any `model_type` (MiniMax-H3 families first-class; others use generic mode-based dispatch and need an explicit `tela_checkpoint`, since upstream tela only ships H3 weights). Steps 1-2 have not been executed in this environment
(no GPU here), and step 5 (end-to-end proof on a supported GPU) is still
open — until step 5 is done, treat tela mode as implemented but
not GPU-proven.

## What tela is

- **sfumato-ai/tela**: a bare-metal C++20/CUDA inference engine
  dedicated to the **MiniMax-H3** family (FL2VA text/first-frame-to-
  video, Ref2VA reference-guided video, H3-Image, plus Ideogram 4.6
  stills and upscalers). Zero Python/PyTorch at runtime.
- Weights stream from SSD with a VRAM budget (`--vram-budget`):
  the full ~54B stack runs down to **3–6 GB VRAM** at roughly
  15–20% slowdown vs full residency.
- Checkpoints live in `$TELA_MODELS` (`~/.tela/models`):
  `diffusion_models/`, `text_encoders/`, `vae/`, `loras/`.
  INT8 DiTs are ~21 GB each; pre-calibrated INT4/W4A8 DiTs are
  ~11.8 GB. `tela pull ref2va --yes` downloads a full recipe
  (~51 GB default: DiT + Qwen3-VL-32B encoder + VAEs).
- CLI shape (from upstream `docs/cli.md`):

  ```bash
  # FL2VA text-to-video / first+last frame
  tela render --checkpoint minimax_h3_fl2va_pruned_int8_convrot.safetensors \
      --prompt "..." --size 736x1280 --frames 124 --audio generate \
      --seed 42 -o out.mp4

  # Ref2VA with a guide video + reference image
  tela render --checkpoint minimax_h3_ref2va_pruned_int8_convrot.safetensors \
      --ref sheet.png:0.92mp --ref guide.mp4 --audio forced \
      --seed 1489 -o out.mp4
  ```

## Compatibility with Antwan / WanGP

- tela is a **separate engine**, not a WanGP plugin: WanGP models
  (LTX, Wan, Bernini, VACE, Kandinsky…) cannot run on it. The adapter
  accepts any `model_type` (generic dispatch), but upstream tela ships
  only MiniMax-H3 weights, so non-H3 jobs still cannot actually render
  on it without a user-supplied checkpoint for the binary to load.
- Antwan's catalog already includes WanGP's MiniMax-H3 builds
  (`minimax_h3_fl2va_pruned`, `minimax_h3_control_pruned`), so the
  user-visible gain of tela would be **VRAM footprint and speed on
  those two model families only**, not new capabilities.
- Prompt format differs: Ref2VA expects MiniMax's structured
  six-section prompt format; Antwan's free-text prompt would need
  translation or a documented quality drop.

## Colab caveats (important)

- Release fatbins ship **sm_86 / sm_89 / sm_120 only** (Ampere,
  Ada, Blackwell). **T4 (sm_75)** needs a from-source build and
  **A100 (sm_80) is unsupported** — i.e. two of the most common
  free Colab GPUs cannot use the release binary. L4 (sm_86) works.
- Weights are tens of GB; first-run download in Colab is slow and
  some checkpoints sit behind license-gated HF repos.
- tela must be installed and run inside the Colab runtime (like the
  bridge), so any integration is a notebook/runner change too.

## Proposed integration (spike, in order)

1. **Binary check** ✅ implemented (opt-in): notebook cell 7 / runner
   `--tela` checks the GPU capability against sm_86/sm_89/sm_120 first
   (clear bail message on T4/A100), installs via upstream `install.sh`
   (pinned to commit `4d3d1c55779b0a8007c13522db038dd539e9a568`; the download must match blob `ac80605ae217d2bc1ac01cd13f8fb38fea2bd725` before it runs — see `colab/colab_runner.py`),
   and runs `tela doctor`.
2. **Weights** ✅ implemented (opt-in, off by default): `PULL_WEIGHTS = True`
   in notebook cell 7 / `--tela-pull` in the runner downloads the recipe
   (`tela pull fl2va --yes`, or the INT4 recipe), resumable/atomic per upstream.
   Tens of GB — never pulled implicitly.
3. **Adapter** ✅ done: `TelaPipeline` next to `CliPipeline` mapping
   Antwan modes → tela flags (FL2VA: `--first-frame`/`--last-frame`;
   Ref2VA: `--ref guide.mp4` + `--ref` images; `--size`, `--frames`,
   `--seed`, `--vram-budget` from a new credential), restricted to
   the MiniMax-H3 model ids (`fl2va_pruned` → FL2VA; `ref2va_pruned` and
   `control_pruned` → Ref2VA guide refs), failing fast on anything else.
4. **Tests** ✅ done: stub `tela` executable (like the CLI tests'
   stub `wgp.py`) covering argv mapping, cancel, and timeout —
   no fake generation claims.
5. **Real GPU proof**: automated in `tools/verify_tela_gpu.sh` —
   capability gate (sm_86/sm_89/sm_120) → install tela if missing →
   `tela doctor` → optional `--pull` → one tiny render built with the
   adapter's own `build_tela_command` → output check. Run it locally on
   a supported GPU, or via the manual **Tela GPU verification** workflow
   (`.github/workflows/tela-gpu.yml`, self-hosted `gpu` runner). Still
   open until it passes once on a real L4+ (the script existing is not
   proof); the final human confirmation is one tiny job through the
   Antwan UI on a supported Colab GPU.

## Verdict

Promising for low-VRAM MiniMax-H3, but niche (one model family),
GPU-architecture-restricted, and heavy (weights). Revisit when a
supported GPU + weights are available for a real spike; until then
the tela adapter (implemented, stub-tested) remains unproven on real
hardware, and WanGP via cli/api/colab is the proven generation path.
