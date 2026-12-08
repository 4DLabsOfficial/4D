#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def ply_vertices(path: Path) -> int | None:
    if not path.is_file():
        return None
    with path.open("rb") as handle:
        for raw_line in handle:
            line = raw_line.decode("ascii", errors="replace").strip()
            if line.startswith("element vertex "):
                return int(line.rsplit(" ", 1)[1])
            if line == "end_header":
                break
    return None


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: summarize_run.py PROJECT_DIR ITERATIONS")

    project = Path(sys.argv[1]).resolve()
    final_step = int(sys.argv[2]) - 1
    result = project / "results"
    ply = result / "ply" / f"point_cloud_{final_step}.ply"
    checkpoint = result / "ckpts" / f"ckpt_{final_step}_rank0.pt"
    video = result / "videos" / f"traj_{final_step}.mp4"
    color_videos = sorted((result / "videos").glob(f"traj_{final_step}_color_*fps.mp4"))
    color_video = color_videos[-1] if color_videos else None
    train_stats_path = result / "stats" / f"train_step{final_step:04d}_rank0.json"
    val_stats_path = result / "stats" / f"val_step{final_step:04d}.json"
    sfm_report_path = project / "dataset" / "sfm_report.json"

    def load_json(path: Path):
        return json.loads(path.read_text()) if path.is_file() else None

    payload = {
        "project_dir": str(project),
        "final_step": final_step,
        "gaussians": ply_vertices(ply),
        "train_stats": load_json(train_stats_path),
        "validation_stats": load_json(val_stats_path),
        "sfm": load_json(sfm_report_path),
        "artifacts": {
            "ply": str(ply) if ply.is_file() else None,
            "checkpoint": str(checkpoint) if checkpoint.is_file() else None,
            "trajectory_video": str(video) if video.is_file() else None,
            "trajectory_color_video": str(color_video) if color_video else None,
        },
        "artifact_bytes": {
            "ply": os.path.getsize(ply) if ply.is_file() else None,
            "checkpoint": os.path.getsize(checkpoint) if checkpoint.is_file() else None,
            "trajectory_video": os.path.getsize(video) if video.is_file() else None,
            "trajectory_color_video": os.path.getsize(color_video) if color_video else None,
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
