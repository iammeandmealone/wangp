"""WanGP model catalog: verified model_type ids (official docs/MODELS.md).

Shared by the REST API (/api/models) and Antwan's model tools
(list_models / model_info / alias detection), so the agent and the UI
always agree on which models exist and which mode each one serves.
"""

from __future__ import annotations

# Model ids verified against WanGP's official docs/MODELS.md (modeltype: links,
# checked 2026-12-28 against wangp.ai / deepbeepmeep/WanGP). The UI also allows
# free text, and WANGP_MODE=api merges get_default_settings() for the chosen model.
NATIVE_MODEL_TYPE = "antwan_native_v1"  # Antwan's own from-scratch model

DEFAULT_MODELS = [
    # --- Video recreate / edit (official "Video editing and outpainting" row) ---
    {
        "model_type": "bernini",
        "name": "Bernini-R — video-to-video + reference images",
        "mode": "video_recreate",
    },
    {
        "model_type": "vace_14B",
        "name": "Wan VACE 14B — masked edits, outpainting, pose/depth/motion control",
        "mode": "video_recreate",
    },
    {
        "model_type": "minimax_h3_control_pruned",
        "name": "MiniMax H3 ControlNet-Union Pruned — explicit controls, audio+video",
        "mode": "video_recreate",
    },
    {
        "model_type": "minimax_h3_ref2va_pruned",
        "name": "MiniMax H3 Ref2VA Pruned — reference images/videos/audio",
        "mode": "video_recreate",
    },
    {
        "model_type": "viggle_remake_edit",
        "name": "Viggle Remake Pruned 20B Edit — remake/edit a video",
        "mode": "video_recreate",
    },
    {
        "model_type": "scail2_14B",
        "name": "SCAIL-2 — character replacement in an existing video",
        "mode": "video_recreate",
    },
    {
        "model_type": "vace_lynx_14B",
        "name": "VACE Lynx 14B — identity-guided face replacement",
        "mode": "video_recreate",
    },
    {
        "model_type": "animate2",
        "name": "Wan 2.2 Animate 2 — motion/expression/camera transfer",
        "mode": "video_recreate",
    },
    # --- General text/image-to-video (official recommended starting points) ---
    {
        "model_type": "t2v_2_2",
        "name": "Wan 2.2 T2V — general text-to-video",
        "mode": "text_to_video",
    },
    {
        "model_type": "i2v_2_2",
        "name": "Wan 2.2 I2V — general image-to-video",
        "mode": "image_to_video",
    },
    {
        "model_type": "ti2v_2_2",
        "name": "Wan 2.2 TI2V 5B — smaller unified text/image-to-video",
        "mode": "image_to_video",
    },
    {
        "model_type": "ltx2_25_22B_distilled",
        "name": "LTX 2.5 Distilled 22B — fast 8-step, video+sound",
        "mode": "text_to_video",
    },
    {
        "model_type": "minimax_h3_fl2va_pruned",
        "name": "MiniMax H3 FL2VA Pruned — text/start/end frame, native stereo audio",
        "mode": "text_to_video",
    },
    {
        "model_type": "k6_lite_distill",
        "name": "Kandinsky 6 Lite Distilled 3B — small, text or start image, 5s/832x480 start",
        "mode": "text_to_video",
    },
    # --- Antwan's own model (the only one on this list that is ours) ---
    {
        "model_type": NATIVE_MODEL_TYPE,
        "name": "Antwan Native v1 — OUR experimental from-scratch model (tiny block world, CPU, trained in-code)",
        "mode": "text_to_video",
    },
]


# Mode keys in DEFAULT_MODELS entries use agent/launcher mode names:
# text_to_video | image_to_video | video_recreate  (video-only: no image-generation models)

MODEL_ALIASES = [
    # (spoken/typed alias fragments, model_type) — first match wins, order matters
    (
        ("h3 control", "h3 controlnet", "controlnet-union", "control union"),
        "minimax_h3_control_pruned",
    ),
    (("h3 ref", "ref2va", "h3 reference"), "minimax_h3_ref2va_pruned"),
    (("h3", "minimax"), "minimax_h3_fl2va_pruned"),
    (("bernini",), "bernini"),
    (("vace lynx", "lynx"), "vace_lynx_14B"),
    (("vace",), "vace_14B"),
    (("viggle", "remake"), "viggle_remake_edit"),
    (("scail",), "scail2_14B"),
    (("animate", "motion transfer"), "animate2"),
    (("ltx",), "ltx2_25_22B_distilled"),
    (("kandinsky", "k6 lite"), "k6_lite_distill"),
    (("wan ti2v", "ti2v"), "ti2v_2_2"),
    (("wan i2v", "i2v"), "i2v_2_2"),
    (("wan t2v", "wan 2.2 t2v", "wan"), "t2v_2_2"),
    # Antwan's own model — checked AFTER upstream aliases so e.g. "wan"
    # still means Wan; only explicit asks land here.
    (
        ("antwan native", "our own model", "our model", "antwan model"),
        NATIVE_MODEL_TYPE,
    ),
]


# Named templates (one per generation tool, with per-tool defaults —
# Video Generator / Video Generator with Ref. / Image Generator ...):
# a template is a saved model + generation defaults. Explicit requests
# (named model/template in chat, params) take priority over templates.
NAMED_TEMPLATES = [
    {
        "name": "Video Generator",
        "mode": "text_to_video",
        "model_type": "ltx2_25_22B_distilled",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 8,
            "seed": -1,
        },
        "aliases": ["ltx fast", "fast video", "distilled"],
    },
    {
        "name": "Video Generator with Ref.",
        "mode": "video_recreate",
        "model_type": "bernini",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 30,
            "seed": -1,
        },
        "aliases": ["bernini", "reference video", "video with ref"],
    },
    {
        "name": "VACE Edit",
        "mode": "video_recreate",
        "model_type": "vace_14B",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 30,
            "seed": -1,
        },
        "aliases": ["vace", "masked edit", "outpaint"],
    },
    {
        "name": "H3 Reference",
        "mode": "video_recreate",
        "model_type": "minimax_h3_ref2va_pruned",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 30,
            "seed": -1,
        },
        "aliases": ["h3 ref", "ref2va", "h3 reference"],
    },
    {
        "name": "Image-to-Video",
        "mode": "image_to_video",
        "model_type": "i2v_2_2",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 30,
            "seed": -1,
        },
        "aliases": ["animate image", "image to video", "i2v"],
    },
    {
        "name": "Wan Text-to-Video",
        "mode": "text_to_video",
        "model_type": "t2v_2_2",
        "defaults": {
            "resolution": "832x480",
            "video_length": 81,
            "num_inference_steps": 30,
            "seed": -1,
        },
        "aliases": ["wan t2v", "wan text"],
    },
]


def _copy_template(t: dict) -> dict:
    """Defensive copy (incl. nested defaults/aliases) of a catalog template,
    so callers can never mutate the shared NAMED_TEMPLATES entries."""
    return {
        **t,
        "defaults": dict(t.get("defaults") or {}),
        "aliases": list(t.get("aliases") or []),
    }


def find_template(name: str | None):
    n = str(name or "").strip().lower()
    if not n:  # whitespace-only used to substring-match the first template
        return None
    hit = next(
        (
            t
            for t in NAMED_TEMPLATES
            if t["name"].lower() == n
            or n in t["name"].lower()
            or any(a in n or n in a for a in t["aliases"])
        ),
        None,
    )
    return _copy_template(hit) if hit else None


def template_for(model_type: str | None = None, mode: str | None = None):
    if model_type:
        hit = next((t for t in NAMED_TEMPLATES if t["model_type"] == model_type), None)
        if hit:
            return _copy_template(hit)
    if mode:
        hit = next((t for t in NAMED_TEMPLATES if t["mode"] == mode), None)
        return _copy_template(hit) if hit else None
    return None


def template_by_alias(text: str | None):
    if not isinstance(text, str):  # never stringify-match reprs of dicts/lists
        return None
    low = text.lower()
    for t in NAMED_TEMPLATES:
        if any(a in low for a in t["aliases"]) or t["model_type"].lower() in low:
            return _copy_template(t)
    return None


def find_model(model_type: str):
    hit = next((m for m in DEFAULT_MODELS if m["model_type"] == model_type), None)
    return dict(hit) if hit else None  # copy: callers must not mutate the catalog


def models_for_mode(mode: str | None = None, query: str = "") -> list[dict]:
    out = [dict(m) for m in DEFAULT_MODELS]  # copies (see find_model)
    if mode:
        want = str(mode)
        out = [m for m in out if m.get("mode") == want]
    q = str(query or "").lower().strip()
    if q:
        out = [m for m in out if q in m["model_type"].lower() or q in m["name"].lower()]
    return out


def detect_model_alias(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    low = text.lower()
    for aliases, model_type in MODEL_ALIASES:
        if any(a in low for a in aliases):
            return model_type
    return None
