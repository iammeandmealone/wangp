"""Antwan Studio custom video model presets built on top of the WanGP pipeline."""

ANTWAN_PRESETS: list[dict] = [
    {
        "id": "antwan_cinema_t2v",
        "name": "Antwan Cinema",
        "mode": "text_to_video",
        "model_type": "t2v_2_2",
        "resolution": "1280x720",
        "video_length": 121,
        "steps": 30,
        "description": "Balanced cinematic text-to-video preset tuned for rich lighting and smooth motion.",
        "prompt_suffix": "cinematic lighting, shallow depth of field, natural motion, filmic grain",
    },
    {
        "id": "antwan_fast_draft",
        "name": "Antwan Draft (Fast)",
        "mode": "text_to_video",
        "model_type": "t2v_2_2",
        "resolution": "832x480",
        "video_length": 73,
        "steps": 8,
        "description": "Quick low-latency preview preset for iterating on prompts before final renders.",
        "prompt_suffix": "",
    },
    {
        "id": "antwan_vertical_reel",
        "name": "Antwan Reel (9:16)",
        "mode": "text_to_video",
        "model_type": "t2v_2_2",
        "resolution": "720x1280",
        "video_length": 121,
        "steps": 20,
        "description": "Vertical social format tuned for Reels, Shorts, and TikTok.",
        "prompt_suffix": "vertical composition, crisp subject framing, dynamic camera",
    },
    {
        "id": "antwan_animate_i2v",
        "name": "Antwan Animate",
        "mode": "image_to_video",
        "model_type": "i2v_2_2",
        "resolution": "832x480",
        "video_length": 81,
        "steps": 24,
        "description": "Smooth image-to-video animation preset preserving start-frame identity.",
        "prompt_suffix": "subtle natural motion, consistent subject, smooth camera",
    },
    {
        "id": "antwan_restyle_v2v",
        "name": "Antwan Restyle",
        "mode": "video_recreate",
        "model_type": "vace_14B",
        "resolution": "832x480",
        "video_length": 81,
        "steps": 24,
        "description": "Video-to-video restyle preset keeping reference motion and camera.",
        "prompt_suffix": "consistent motion and camera, cohesive visual style",
    },
]


def list_presets(mode: str | None = None) -> list[dict]:
    """Preset dicts (copies — callers must never mutate ANTWAN_PRESETS)."""
    want = str(mode) if mode else None
    return [dict(p) for p in ANTWAN_PRESETS if want is None or p["mode"] == want]
