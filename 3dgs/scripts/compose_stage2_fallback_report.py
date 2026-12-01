#!/usr/bin/env python3
"""Compose the adaptive Stage2/Stage3 SfM/alignment hand-off into one report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fallback-request", type=Path, required=True)
    parser.add_argument("--sfm-manifest", type=Path, required=True)
    parser.add_argument("--alignment-report", type=Path)
    parser.add_argument("--alignment-log", type=Path)
    parser.add_argument("--min-sfm-registration-ratio", type=float, default=0.55)
    parser.add_argument("--max-sfm-missing-run", type=int, default=160)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 0.0 <= args.min_sfm_registration_ratio <= 1.0:
        raise SystemExit("min-sfm-registration-ratio must be between zero and one")
    if args.max_sfm_missing_run < 0:
        raise SystemExit("max-sfm-missing-run must be non-negative")

    fallback = load(args.fallback_request.resolve())
    sfm = load(args.sfm_manifest.resolve())
    alignment = None
    if args.alignment_report is not None and args.alignment_report.is_file():
        alignment = load(args.alignment_report.resolve())
    alignment_failure = None
    if alignment is None:
        alignment_failure = {
            "status": "rejected",
            "reason": "whole_worldmirror_not_globally_sim3_consistent",
            "log": str(args.alignment_log) if args.alignment_log is not None else None,
        }
    final = sfm["global_bundle_adjustment"]
    sfm_registered_images = int(final["registered_images"])
    sfm_registration_ratio = float(sfm["registration_ratio"])
    worldmirror_seed_images = int(fallback["worldmirror_seed_images"])

    temporal_coverage = sfm.get("temporal_coverage", {})
    maximum_missing_run = int(
        temporal_coverage.get("maximum_unregistered_run", 0)
    )
    leading_missing = int(
        temporal_coverage.get("leading_unregistered_images", 0)
    )
    trailing_missing = int(
        temporal_coverage.get("trailing_unregistered_images", 0)
    )
    sfm_is_complete = (
        sfm_registration_ratio >= args.min_sfm_registration_ratio
        and maximum_missing_run <= args.max_sfm_missing_run
        and leading_missing <= args.max_sfm_missing_run
        and trailing_missing <= args.max_sfm_missing_run
    )
    if alignment is not None and sfm_is_complete:
        training_path = "aligned-worldmirror"
    elif sfm_is_complete:
        training_path = "independent-sfm"
    else:
        # A partial SfM component can score well on its own views while omitting
        # whole rooms or corridors. Preserve the complete native WorldMirror
        # model in that case instead of publishing a sharp but truncated map.
        training_path = "native-worldmirror"

    worldmirror_used = training_path != "independent-sfm"
    alignment_inliers = int(alignment["inliers"]) if alignment is not None else 0
    native_worldmirror = training_path == "native-worldmirror"
    registered_images = (
        worldmirror_seed_images if native_worldmirror else sfm_registered_images
    )
    registration_ratio = registered_images / int(sfm["input_images"])
    payload = {
        "schema_version": 3,
        "method": (
            "adaptive-independent-two-level-sfm-"
            "whole-worldmirror-ransac-sim3-gsplat"
            if training_path == "aligned-worldmirror"
            else (
                "adaptive-native-worldmirror-continuity-gsplat"
                if native_worldmirror
                else "adaptive-independent-two-level-sfm-gsplat"
            )
        ),
        "training_initialization": (
            "ffgs" if worldmirror_used else "sfm"
        ),
        "training_dataset": (
            "native-worldmirror"
            if native_worldmirror
            else "independent-two-level-sfm"
        ),
        "training_view_images": registered_images,
        "worldmirror_initialization_used": worldmirror_used,
        "pycolmap_version": sfm["pycolmap_version"],
        "cuda": bool(sfm["pycolmap_cuda"]),
        "input_images": int(sfm["input_images"]),
        "worldmirror_seed_images": worldmirror_seed_images,
        "active_worldmirror_seed_images": (
            worldmirror_seed_images if native_worldmirror else alignment_inliers
        ),
        "skipped_worldmirror_seed_images": (
            0 if native_worldmirror else worldmirror_seed_images - alignment_inliers
        ),
        "main_map_requested_images": int(sfm["main_map_requested_images"]),
        "main_map_registered_images": int(sfm["main_map"]["registered_images"]),
        "main_map_registration_ratio": (
            int(sfm["main_map"]["registered_images"])
            / int(sfm["main_map_requested_images"])
        ),
        "main_model_source": (
            "independent-two-level-sfm-aligned-worldmirror"
            if training_path == "aligned-worldmirror"
            else (
                "single-native-worldmirror"
                if native_worldmirror
                else "independent-two-level-sfm"
            )
        ),
        "adaptive_fallback": {
            "used": True,
            "trigger": fallback,
            "sfm_registration_recovery": sfm["registration_recovery"],
            "training_path": training_path,
            "sfm_acceptance": {
                "accepted": sfm_is_complete,
                "minimum_registration_ratio": args.min_sfm_registration_ratio,
                "maximum_missing_run": args.max_sfm_missing_run,
            },
        },
        "remaining_requested_images": int(sfm["remaining_requested_images"]),
        "registered_images": registered_images,
        "additional_registered_images": max(
            0, registered_images - worldmirror_seed_images
        ),
        "registration_ratio": registration_ratio,
        "sparse_points": 0 if native_worldmirror else int(final["points3D"]),
        "seed_cameras_fixed": native_worldmirror,
        "independent_sfm": {
            "registered_images": sfm_registered_images,
            "registration_ratio": sfm_registration_ratio,
            "sparse_points": int(final["points3D"]),
            "temporal_coverage": temporal_coverage,
        },
        "final_bundle_adjustment": sfm["global_bundle_adjustment"],
        "worldmirror_alignment": alignment or alignment_failure,
        "matching": sfm["feature_matching"],
        "timings": {
            **sfm["timings"],
            "fixed_seed_attempt_seconds": float(
                fallback.get("timings", {}).get("total_seconds", 0.0)
            ),
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "method": payload["method"],
                "registered_images": registered_images,
                "registration_ratio": payload["registration_ratio"],
                "training_path": training_path,
                "worldmirror_alignment_inliers": alignment_inliers,
                "worldmirror_initialization_used": worldmirror_used,
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
