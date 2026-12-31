#!/usr/bin/env python3
"""Queue a whole video series from a written spec file, episode by episode.

Usage:
  python tools/series_build.py series.json --dry-run          # check + print the plan
  python tools/series_build.py series.json --api http://127.0.0.1:8000
                                           # queue every episode (needs WANGP_API_KEY if the site has one)

Spec file (JSON):
{
  "series": "Seeing in 3D",                 # series title (required)
  "style": "dark studio, glowing point clouds, bold type",   # added to every shot
  "mode": "text_to_video",                  # optional, default text_to_video
  "resolution": "832x480", "video_length": 81, "num_inference_steps": 30, "seed": -1,
  "episodes": [                             # 1 to 50 episodes
    {"title": "Photos to 3D in 60 seconds",
     "shots": ["orbit around a mug, 30 photos appear", "point cloud grows"]}  # 1 to 12 shots each
  ]
}

Each episode is queued through the existing series endpoint, so its shots run in order on the
normal job queue. A manifest with every job id is written to data/series/<series>.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

MODES = {"text_to_video", "image_to_video", "video_recreate"}
ROOT = Path(__file__).resolve().parents[1]


def load_spec(path: Path) -> dict:
    """Read and check a series spec. Raises ValueError with a plain message on any problem."""
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {path}: {e}") from e
    if not isinstance(spec, dict):
        raise ValueError("the spec must be a JSON object")
    title = str(spec.get("series") or "").strip()
    if not title:
        raise ValueError('"series" (the series title) is required')
    mode = str(spec.get("mode") or "text_to_video")
    if mode not in MODES:
        raise ValueError(f'"mode" must be one of {sorted(MODES)}')
    episodes = spec.get("episodes")
    if not isinstance(episodes, list) or not (1 <= len(episodes) <= 50):
        raise ValueError('"episodes" needs 1 to 50 entries')
    for n, ep in enumerate(episodes, 1):
        if not isinstance(ep, dict):
            raise ValueError(f"episode {n} must be an object")
        shots = ep.get("shots")
        if not isinstance(shots, list) or not (1 <= len(shots) <= 12):
            raise ValueError(f"episode {n} needs 1 to 12 shots")
        for k, text in enumerate(shots, 1):
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise ValueError(
                    f"episode {n}, shot {k}: write 1 to 500 characters of text"
                )
    return spec


def plan(spec: dict) -> list[dict]:
    """The episode list exactly as it would be queued (no network)."""
    return [
        {
            "episode": n,
            "title": str(ep.get("title") or f"Episode {n}"),
            "shots": [s.strip() for s in ep["shots"]],
        }
        for n, ep in enumerate(spec["episodes"], 1)
    ]


def _post(api: str, path: str, fields: dict, key: str) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(
        api.rstrip("/") + path, data=data, headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read(2_000_000).decode("utf-8"))


def _create_session(api: str, key: str) -> str:
    req = urllib.request.Request(
        api.rstrip("/") + "/api/oris/sessions",
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            **({"X-API-Key": key} if key else {}),
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(2_000_000).decode("utf-8"))["id"]


def queue(spec: dict, api: str, key: str) -> dict:
    """Queue every episode and return the manifest (also saved to data/series/)."""
    session_id = _create_session(api, key)
    manifest = {"series": spec["series"], "session_id": session_id, "episodes": []}
    for ep in plan(spec):
        fields = {
            "topic": f"{spec['series']} — {ep['title']}",
            "mode": spec.get("mode", "text_to_video"),
            "style_prompt": spec.get("style", ""),
            "resolution": spec.get("resolution", "832x480"),
            "video_length": spec.get("video_length", 81),
            "num_inference_steps": spec.get("num_inference_steps", 30),
            "seed": spec.get("seed", -1),
            "shot_prompts": json.dumps(ep["shots"]),
        }
        result = _post(api, f"/api/oris/sessions/{session_id}/series", fields, key)
        manifest["episodes"].append(
            {
                "episode": ep["episode"],
                "title": ep["title"],
                "series_id": result.get("series_id", ""),
                "shots": result.get("shots", []),
            }
        )
        print(
            f"queued episode {ep['episode']}: {ep['title']} ({len(ep['shots'])} shots)"
        )
    out_dir = ROOT / "data" / "series"
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", spec["series"].lower()).strip("-") or "series"
    out = out_dir / f"{slug}.json"
    out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"manifest: {out}")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("spec", type=Path, help="series spec JSON file")
    ap.add_argument(
        "--api", default="http://127.0.0.1:8000", help="Antwan server address"
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="check the spec and print the plan only"
    )
    args = ap.parse_args(argv)
    try:
        spec = load_spec(args.spec)
    except ValueError as e:
        print(f"Spec problem: {e}", file=sys.stderr)
        return 2
    eps = plan(spec)
    total = sum(len(e["shots"]) for e in eps)
    print(
        f"Series: {spec['series']} — {len(eps)} episode(s), {total} shot(s), mode {spec.get('mode', 'text_to_video')}"
    )
    for e in eps:
        print(f"  Episode {e['episode']}: {e['title']}")
        for k, s in enumerate(e["shots"], 1):
            print(f"    shot {k}: {s}")
    if args.dry_run:
        print("Dry run: nothing was queued.")
        return 0
    queue(spec, args.api, os.environ.get("WANGP_API_KEY", "").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
