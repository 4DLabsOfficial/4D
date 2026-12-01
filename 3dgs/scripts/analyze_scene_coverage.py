#!/usr/bin/env python3
"""Measure registered real-video coverage before optional synthetic filling."""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np
import pycolmap


FRAME_INDEX = re.compile(r"frame_(\d+)")


def source_frame_index(name: str) -> int:
    match = FRAME_INDEX.search(name)
    if match is None:
        raise ValueError(f"cannot recover source frame index from {name!r}")
    return int(match.group(1))


def rotation_angle_degrees(left: np.ndarray, right: np.ndarray) -> float:
    relative = left.T @ right
    cosine = float(np.clip((np.trace(relative) - 1.0) * 0.5, -1.0, 1.0))
    return math.degrees(math.acos(cosine))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reconstruction", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--gap-seconds",
        type=float,
        default=1.0,
        help="A source-video interval longer than this is considered uncovered.",
    )
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    source_fps = float(manifest["source_fps"])
    total_source_frames = int(manifest["source_total_frames"])
    threshold_frames = max(1, round(args.gap_seconds * source_fps))

    reconstruction = pycolmap.Reconstruction(str(args.reconstruction))
    cameras: list[tuple[int, str, np.ndarray, np.ndarray]] = []
    for image in reconstruction.images.values():
        index = source_frame_index(image.name)
        cam_to_world = image.cam_from_world().inverse().matrix()
        cameras.append(
            (index, image.name, cam_to_world[:, :3], cam_to_world[:, 3])
        )
    cameras.sort(key=lambda value: (value[0], value[1]))
    if not cameras:
        raise SystemExit("reconstruction contains no registered images")

    source_indices = [camera[0] for camera in cameras]
    boundaries = [-1, *source_indices, total_source_frames]
    gaps: list[dict[str, float | int]] = []
    for left, right in zip(boundaries, boundaries[1:]):
        missing = right - left - 1
        if missing > threshold_frames:
            gaps.append(
                {
                    "after_source_frame": left,
                    "before_source_frame": right,
                    "missing_source_frames": missing,
                    "duration_seconds": missing / source_fps,
                }
            )

    source_steps = np.diff(np.asarray(source_indices, dtype=np.int64))
    translation_steps: list[float] = []
    rotation_steps: list[float] = []
    for left, right in zip(cameras, cameras[1:]):
        translation_steps.append(float(np.linalg.norm(right[3] - left[3])))
        rotation_steps.append(rotation_angle_degrees(left[2], right[2]))

    payload = {
        "schema_version": 1,
        "registered_real_frames": len(cameras),
        "source_total_frames": total_source_frames,
        "source_fps": source_fps,
        "first_registered_source_frame": source_indices[0],
        "last_registered_source_frame": source_indices[-1],
        "gap_threshold_frames": threshold_frames,
        "gap_threshold_seconds": args.gap_seconds,
        "max_registered_source_step_frames": int(source_steps.max()),
        "max_registered_source_step_seconds": float(source_steps.max() / source_fps),
        "median_registered_source_step_frames": float(np.median(source_steps)),
        "uncovered_temporal_intervals": gaps,
        "worldstereo_fill_views": 0 if not gaps else None,
        "worldstereo_decision": (
            "skip-no-uncovered-real-video-intervals"
            if not gaps
            else "candidate-intervals-require-view-planning"
        ),
        "consecutive_pose_motion": {
            "median_translation": float(np.median(translation_steps)),
            "max_translation": float(np.max(translation_steps)),
            "median_rotation_degrees": float(np.median(rotation_steps)),
            "max_rotation_degrees": float(np.max(rotation_steps)),
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
