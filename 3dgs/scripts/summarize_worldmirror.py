#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def ply_vertex_count(path: Path) -> int | None:
    with path.open("rb") as handle:
        for raw_line in handle:
            line = raw_line.decode("ascii", errors="replace").strip()
            if line.startswith("element vertex "):
                return int(line.rsplit(" ", 1)[-1])
            if line == "end_header":
                break
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize an official WorldMirror 2.0 job")
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--worldmirror-dir", type=Path, required=True)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--started-at", type=int, required=True)
    args = parser.parse_args()

    project_dir = args.project_dir.resolve()
    worldmirror_dir = args.worldmirror_dir.resolve()
    model = worldmirror_dir / "gaussians.ply"
    points = worldmirror_dir / "points.ply"
    timings_path = worldmirror_dir / "pipeline_timing.json"
    try:
        upstream_timings = json.loads(timings_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        upstream_timings = None

    image_suffixes = {".jpg", ".jpeg", ".png", ".webp"}
    selected_frames = (
        sum(
            1
            for path in args.input_dir.iterdir()
            if path.is_file() and path.suffix.lower() in image_suffixes
        )
        if args.input_dir.is_dir()
        else None
    )
    payload = {
        "schema_version": 1,
        "algorithm": "hy-world-2.0-worldmirror-official",
        "elapsed_seconds": max(0, int(time.time()) - args.started_at),
        "selected_frames": selected_frames,
        "gaussians": ply_vertex_count(model),
        "files": {
            "model_ply_bytes": model.stat().st_size,
            "points_ply_bytes": points.stat().st_size if points.is_file() else None,
        },
        "upstream_timings": upstream_timings,
    }
    (project_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
