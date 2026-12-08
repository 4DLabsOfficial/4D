#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def load_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return value if isinstance(value, dict) else None


def ply_vertex_count(path: Path) -> int | None:
    if not path.is_file():
        return None
    with path.open("rb") as handle:
        for raw_line in handle:
            line = raw_line.decode("ascii", errors="replace").strip()
            if line.startswith("element vertex "):
                return int(line.rsplit(" ", 1)[-1])
            if line == "end_header":
                break
    return None


def file_bytes(path: Path) -> int | None:
    return path.stat().st_size if path.is_file() else None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Summarize the deployable WorldMirror + COLMAP + gsplat scene pipeline"
    )
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--worldmirror-manifest", type=Path, required=True)
    parser.add_argument("--colmap-manifest", type=Path, required=True)
    parser.add_argument("--alignment", type=Path, required=True)
    parser.add_argument("--fallback-alignment", type=Path)
    parser.add_argument("--merge-report", type=Path)
    parser.add_argument("--initialization", choices=("ffgs", "sfm"), required=True)
    parser.add_argument("--validation-stats", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--preview", type=Path, required=True)
    parser.add_argument("--gpus", required=True)
    parser.add_argument("--batch-size", type=int, required=True)
    parser.add_argument("--training-steps", type=int, required=True)
    parser.add_argument("--sh-degree", type=int, required=True)
    parser.add_argument("--started-at", type=int, required=True)
    args = parser.parse_args()

    project_dir = args.project_dir.resolve()
    worldmirror = load_json(args.worldmirror_manifest.resolve()) or {}
    colmap = load_json(args.colmap_manifest.resolve()) or {}
    alignment = load_json(args.alignment.resolve()) or {}
    fallback_alignment = (
        load_json(args.fallback_alignment.resolve())
        if args.fallback_alignment
        else None
    )
    merge = load_json(args.merge_report.resolve()) if args.merge_report else None
    validation = load_json(args.validation_stats.resolve())
    gpu_ids = [int(value) for value in args.gpus.split(",") if value]
    global_batch_size = len(gpu_ids) * args.batch_size
    forced_sfm_ablation = bool(
        merge
        and merge.get("reason") == "forced_sfm_initialization_for_ablation"
    )

    payload = {
        "schema_version": 3,
        "algorithm": (
            "colmap42-two-level-gpu-ba-gsplat-default-sh3-multigpu"
            if forced_sfm_ablation
            else (
                "worldmirror2-parallel-chunks-colmap42-two-level-sim3-"
                "gsplat-default-sh3-multigpu"
            )
        ),
        "elapsed_seconds": max(0, int(time.time()) - args.started_at),
        "worldmirror": {
            "used_for_initialization": args.initialization == "ffgs",
            "selected_frames": worldmirror.get(
                "selected_frame_count",
                len(worldmirror.get("worldmirror_frames", [])),
            ),
            "target_size": worldmirror.get("effective_target_size"),
            "sample_fps": worldmirror.get("sample_fps"),
            "chunk_frames": worldmirror.get("chunk_frames"),
            "overlap_frames": worldmirror.get("overlap_frames"),
        },
        "colmap": {
            "input_fps": 8,
            "pycolmap_version": colmap.get("pycolmap_version"),
            "cuda": colmap.get("pycolmap_cuda"),
            "method": colmap.get("method"),
            "input_images": colmap.get("input_images"),
            "main_map_requested_images": colmap.get("main_map_requested_images"),
            "remaining_requested_images": colmap.get("remaining_requested_images"),
            "main_map": colmap.get("main_map"),
            "registration_recovery": colmap.get("registration_recovery"),
            "registration": colmap.get("registration"),
            "triangulation": colmap.get("triangulation"),
            "global_bundle_adjustment": colmap.get("global_bundle_adjustment"),
            "registration_ratio": colmap.get("registration_ratio"),
            "timings": colmap.get("timings"),
        },
        "alignment": {
            "method": "16-frame-primary-with-8-frame-failed-interval-recovery",
            "max_median_center_error_ratio": alignment.get(
                "max_median_center_error_ratio"
            ),
            "max_median_rotation_error_degrees": alignment.get(
                "max_median_rotation_error_degrees"
            ),
            "aligned_chunks": int(alignment.get("aligned_chunks") or 0)
            + int((fallback_alignment or {}).get("aligned_chunks") or 0),
            "primary": alignment,
            "fallback": fallback_alignment,
        },
        "initial_gaussian_merge": merge,
        "training": {
            "strategy": "default",
            "initialization": args.initialization,
            "trainer": (
                "simple_trainer_worldmirror.py"
                if args.initialization == "ffgs"
                else "simple_trainer.py"
            ),
            "gpus": gpu_ids,
            "gpu_count": len(gpu_ids),
            "batch_size_per_gpu": args.batch_size,
            "global_batch_size": global_batch_size,
            "steps": args.training_steps,
            "real_view_observations": args.training_steps * global_batch_size,
            "data_factor": 1,
            "sh_degree": args.sh_degree,
            "packed": True,
            "ppisp": False,
        },
        "validation": validation,
        "gaussians": ply_vertex_count(args.model.resolve()),
        "artifacts": {
            "model_ply_bytes": file_bytes(args.model.resolve()),
            "checkpoint_bytes": file_bytes(args.checkpoint.resolve()),
            "preview_video_bytes": file_bytes(args.preview.resolve()),
        },
    }
    output_path = project_dir / "summary.json"
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
