#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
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
    parser = argparse.ArgumentParser(description="Summarize a hybrid scene experiment")
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--frame-manifest", type=Path, required=True)
    parser.add_argument("--registration-report", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--gpu-count", type=int, required=True)
    parser.add_argument("--batch-size", type=int, required=True)
    parser.add_argument("--training-steps", type=int, required=True)
    parser.add_argument("--effective-training-steps", type=int, required=True)
    parser.add_argument("--validation-stats", type=Path)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--started-at", type=int, required=True)
    parser.add_argument("--elapsed-seconds-override", type=int)
    args = parser.parse_args()

    frame_manifest = json.loads(args.frame_manifest.read_text(encoding="utf-8"))
    registration = json.loads(args.registration_report.read_text(encoding="utf-8"))
    validation = None
    if args.validation_stats is not None and args.validation_stats.is_file():
        validation = json.loads(args.validation_stats.read_text(encoding="utf-8"))
    payload = {
        "schema_version": 4,
        "input_kind": frame_manifest.get("input_kind", "video"),
        "source_image_count": frame_manifest.get("source_image_count"),
        "candidate_images": frame_manifest["total_training_frames"],
        "image_selection_policy": frame_manifest.get("selection_policy"),
        "algorithm": registration["method"],
        "training_initialization": registration.get(
            "training_initialization", "ffgs"
        ),
        "training_dataset": registration.get("training_dataset", "fixed-seed-hybrid"),
        "training_view_images": registration.get(
            "training_view_images", registration["registered_images"]
        ),
        "worldmirror_initialization_used": registration.get(
            "worldmirror_initialization_used", True
        ),
        "precision": "bf16",
        "quality_profile": os.environ.get("SCENE_QUALITY_PROFILE", "stage5"),
        "dense_max_edge": frame_manifest.get("dense_max_edge", frame_manifest.get("effective_target_size")),
        "pixel_coordinate_policy": frame_manifest.get("pixel_coordinate_policy", "identical"),
        "dense_refine_stop": os.environ.get("WORLDMIRROR_DENSE_REFINE_STOP", "1000")
            if registration.get("training_initialization", "ffgs") == "ffgs" else None,
        "validation_scope": "fitted-view subset; upstream HY train/test images overlap",
        "gpu_count": args.gpu_count,
        "batch_size_per_gpu": args.batch_size,
        "global_batch_size": args.gpu_count * args.batch_size,
        "worldmirror_frames": len(frame_manifest["worldmirror_frames"]),
        "additional_real_frames": len(frame_manifest["additional_real_frames"]),
        "registered_images": registration["registered_images"],
        "additional_registered_images": registration["additional_registered_images"],
        "sparse_points": registration["sparse_points"],
        "seed_cameras_fixed": registration["seed_cameras_fixed"],
        "active_worldmirror_seed_images": registration.get(
            "active_worldmirror_seed_images"
        ),
        "skipped_worldmirror_seed_images": registration.get(
            "skipped_worldmirror_seed_images"
        ),
        "main_map_requested_images": registration.get(
            "main_map_requested_images"
        ),
        "main_map_registered_images": registration.get(
            "main_map_registered_images"
        ),
        "remaining_requested_images": registration.get(
            "remaining_requested_images"
        ),
        "main_model_source": registration.get("main_model_source"),
        "adaptive_fallback": registration.get("adaptive_fallback"),
        "worldmirror_alignment": registration.get("worldmirror_alignment"),
        "independent_sfm": registration.get("independent_sfm"),
        "final_bundle_adjustment": registration.get("final_bundle_adjustment"),
        "distributed_training_steps": args.training_steps,
        "effective_training_steps": args.effective_training_steps,
        "real_view_observations": (
            args.training_steps * args.gpu_count * args.batch_size
        ),
        "gaussians": ply_vertex_count(args.model),
        "model_ply_bytes": args.model.stat().st_size,
        "registration_timings": registration.get("timings"),
        "validation": validation,
        "preview_video_bytes": (
            args.preview.stat().st_size
            if args.preview is not None and args.preview.is_file()
            else None
        ),
        "elapsed_seconds": (
            max(0, args.elapsed_seconds_override)
            if args.elapsed_seconds_override is not None
            else max(0, int(time.time()) - args.started_at)
        ),
    }
    output_path = args.project_dir / "summary.json"
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
