#!/usr/bin/env python3
"""Render merged distributed gsplat checkpoints without buffering all frames."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
from pathlib import Path

import numpy as np
import torch
from datasets.colmap import Parser
from gsplat.rendering import rasterization
from preview_camera_path import sample_camera_path
from preview_timing import presentation_counts, source_timeline

SPLAT_KEYS = ("means", "scales", "quats", "opacities", "sh0", "shN")
FRAME_INDEX = re.compile(r"frame_(\d+)")


def _source_frame_index(name: str) -> tuple[int, str]:
    match = FRAME_INDEX.search(name)
    return (int(match.group(1)) if match else 2**63 - 1, name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fps", type=float, default=30.0)
    parser.add_argument("--frame-manifest", type=Path)
    parser.add_argument("--source-video", type=Path)
    parser.add_argument("--full-trajectory", action="store_true",
                        help="Render every video time tick or every source photo pose")
    parser.add_argument("--crf", type=int, default=18)
    parser.add_argument(
        "--normalize-world-space",
        action="store_true",
        help=(
            "Apply gsplat's COLMAP world-space normalization. This must match "
            "the trainer configuration used to create the checkpoint."
        ),
    )
    parser.add_argument(
        "--sh-degree",
        type=int,
        default=None,
        help="Override the checkpoint SH degree; defaults to all stored coefficients",
    )
    args = parser.parse_args()
    variant = os.environ.get("SCENE_HYBRID_VARIANT")
    # The running queue pins the shell entrypoint hash. Existing jobs can
    # receive a preview-only fix without changing that hash or their models.
    args.full_trajectory = args.full_trajectory or variant in {"stage5", "stage6"}
    # Existing workers already running the shell pipeline must also get correct
    # playback timing without restarting their training or rewriting live scripts.
    if args.frame_manifest is None:
        project = args.output.resolve().parent.parent
        candidate = (
            project / "registration/stage6_preview_manifest.json"
            if variant == "stage6" else project / "frames/manifest.json"
        )
        if candidate.is_file():
            args.frame_manifest = candidate
    if args.frame_manifest is not None and args.source_video is None:
        source = json.loads(args.frame_manifest.read_text()).get("source_video")
        if source and Path(source).is_file():
            args.source_video = Path(source)

    dataset = Parser(
        data_dir=str(args.data_dir.resolve()),
        factor=1,
        normalize=args.normalize_world_space,
        test_every=8,
    )
    order = sorted(
        range(len(dataset.image_names)),
        key=lambda index: _source_frame_index(dataset.image_names[index]),
    )
    if not order:
        raise SystemExit("dataset contains no registered cameras")
    timeline = None
    repeats = [1] * len(order)
    output_fps = args.fps
    render_cameras = []
    if args.full_trajectory:
        if args.frame_manifest is None:
            raise SystemExit("--full-trajectory requires --frame-manifest")
        timeline = source_timeline(
            [dataset.image_names[i] for i in order], args.frame_manifest, args.source_video
        )
        manifest = json.loads(args.frame_manifest.read_text(encoding="utf-8"))
        is_images = manifest.get("input_kind") == "images"
        if is_images:
            output_fps = 1.0 / float(manifest.get("preview_seconds_per_image", 0.5))
            total_images = int(manifest["source_total_frames"])
            target_times = np.arange(total_images, dtype=np.float64) / output_fps
            source_entries = {
                int(entry["source_frame_index"]): entry
                for key in ("worldmirror_frames", "additional_real_frames")
                for entry in manifest.get(key, [])
            }
            if set(source_entries) != set(range(total_images)):
                raise SystemExit("image preview manifest does not cover all source images")
        else:
            target_times = np.arange(
                math.ceil(timeline["duration_seconds"] * output_fps - 1e-9),
                dtype=np.float64,
            ) / output_fps
        observed_poses = np.asarray([dataset.camtoworlds[i] for i in order])
        observed_intrinsics = np.asarray([
            dataset.Ks_dict[dataset.camera_ids[i]] for i in order
        ])
        sampled_poses, sampled_intrinsics, provenance = sample_camera_path(
            timeline["source_times_seconds"], observed_poses,
            observed_intrinsics, target_times,
        )
        timeline["gap_policy"] = "translation_linear_rotation_slerp"
        timeline["boundary_policy"] = "clamp_first_and_last_observed_camera"
        timeline["pose_provenance"] = "interpolated_not_measured_for_unregistered_frames"
        for index, target in enumerate(target_times):
            entry = source_entries[index] if is_images else None
            render_cameras.append((
                sampled_poses[index], sampled_intrinsics[index], 1,
                {
                    "output_index": index,
                    "image_name": (
                        entry["name"] if entry is not None
                        else f"trajectory_{index:08d}.jpg"
                    ),
                    "source_image": entry.get("source_image") if entry is not None else None,
                    "source_frame_index": index if is_images else None,
                    "presentation_time_seconds": round(float(target), 6),
                    "encoded_frame_count": 1,
                    **provenance[index],
                },
            ))
    elif args.frame_manifest is not None:
        timeline = source_timeline(
            [dataset.image_names[i] for i in order], args.frame_manifest, args.source_video
        )
        repeats = presentation_counts(
            timeline["source_times_seconds"], timeline["duration_seconds"], args.fps
        )
    elif args.source_video is not None:
        raise SystemExit("--source-video requires --frame-manifest")
    if not args.full_trajectory:
        # Historical non-Stage6 paths retain their original registered-view
        # rendering behavior, including the old one-frame-per-camera output.
        for output_index, image_index in enumerate(order):
            camera_id = dataset.camera_ids[image_index]
            render_cameras.append((
                dataset.camtoworlds[image_index], dataset.Ks_dict[camera_id],
                repeats[output_index],
                {
                    "output_index": output_index,
                    "image_name": dataset.image_names[image_index],
                    "source_frame_index": _source_frame_index(
                        dataset.image_names[image_index]
                    )[0],
                    "encoded_frame_count": repeats[output_index],
                },
            ))

    shards: list[dict[str, torch.Tensor]] = []
    steps: set[int] = set()
    for path in args.checkpoint:
        checkpoint = torch.load(path, map_location="cpu", weights_only=True)
        steps.add(int(checkpoint["step"]))
        shard = checkpoint["splats"]
        missing = [key for key in SPLAT_KEYS if key not in shard]
        if missing:
            raise SystemExit(f"checkpoint is missing {missing}: {path}")
        shards.append(shard)
    if len(steps) != 1:
        raise SystemExit(f"checkpoint steps differ: {sorted(steps)}")

    device = torch.device("cuda:0")
    splats = {
        key: torch.cat([shard[key] for shard in shards], dim=0).to(device)
        for key in SPLAT_KEYS
    }
    colors = torch.cat([splats["sh0"], splats["shN"]], dim=1)
    coefficient_count = int(colors.shape[1])
    coefficient_root = math.isqrt(coefficient_count)
    if coefficient_root * coefficient_root != coefficient_count:
        raise SystemExit(
            f"SH coefficient count is not a square: {coefficient_count}"
        )
    stored_sh_degree = coefficient_root - 1
    sh_degree = stored_sh_degree if args.sh_degree is None else args.sh_degree
    if not 0 <= sh_degree <= stored_sh_degree:
        raise SystemExit(
            f"SH degree must be between 0 and {stored_sh_degree}; got {sh_degree}"
        )
    width, height = dataset.imsize_dict[dataset.camera_ids[order[0]]]

    args.output.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(output_fps),
            "-i",
            "-",
            "-an",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            str(args.crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(args.output),
        ],
        stdin=subprocess.PIPE,
    )
    assert ffmpeg.stdin is not None

    camera_order: list[dict[str, int | str]] = []
    try:
        with torch.inference_mode():
            for pose, K, repeat, entry in render_cameras:
                camtoworld = torch.from_numpy(
                    np.asarray(pose)
                ).float().to(device)[None]
                intrinsic = torch.from_numpy(
                    np.asarray(K)
                ).float().to(device)[None]
                renders, _, _ = rasterization(
                    means=splats["means"],
                    quats=splats["quats"],
                    scales=torch.exp(splats["scales"]),
                    opacities=torch.sigmoid(splats["opacities"]),
                    colors=colors,
                    viewmats=torch.linalg.inv(camtoworld),
                    Ks=intrinsic,
                    width=width,
                    height=height,
                    packed=True,
                    sh_degree=sh_degree,
                    render_mode="RGB",
                )
                frame = (
                    renders[0]
                    .clamp(0, 1)
                    .mul(255)
                    .byte()
                    .cpu()
                    .numpy()
                )
                frame_bytes = np.ascontiguousarray(frame).tobytes()
                for _ in range(repeat):
                    ffmpeg.stdin.write(frame_bytes)
                camera_order.append(entry)
    finally:
        ffmpeg.stdin.close()
        return_code = ffmpeg.wait()
    if return_code != 0:
        raise SystemExit(f"ffmpeg exited with code {return_code}")

    metadata_path = args.output.with_suffix(".json")
    metadata_path.write_text(
        json.dumps(
            {
                "checkpoint_step": next(iter(steps)),
                "gaussians": int(splats["means"].shape[0]),
                "width": width,
                "height": height,
                "fps": output_fps,
                "playback_timeline": timeline,
                "encoded_frames": sum(entry["encoded_frame_count"] for entry in camera_order),
                "duration_seconds": sum(entry["encoded_frame_count"] for entry in camera_order) / output_fps,
                "normalize_world_space": args.normalize_world_space,
                "sh_degree": sh_degree,
                "stored_sh_degree": stored_sh_degree,
                "frames": camera_order,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Rendered {len(camera_order)} trajectory frames from {len(order)} observed cameras to {args.output}")


if __name__ == "__main__":
    main()
