#!/usr/bin/env python3
"""Prepare every supplied photo exactly once; never apply video frame selection."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path


def image_plan(directory: Path, seed_cap: int = 32) -> list[dict]:
    if not directory.is_dir() or not 1 <= seed_cap <= 64:
        raise ValueError("image directory and seed cap (1..64) are required")
    paths = sorted(
        (p for p in directory.iterdir() if p.is_file()
         and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}),
        key=lambda p: tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                            for part in re.split(r"(\d+)", p.name)) + ((0, p.name),),
    )
    if len(paths) < 2:
        raise ValueError("at least two source photographs are required")
    count = min(seed_cap, len(paths))
    seeds = {round(i * (len(paths) - 1) / (count - 1)) for i in range(count)} if count > 1 else {0}
    plan = []
    for index, path in enumerate(paths):
        is_seed = index in seeds
        plan.append({"name": f"frame_{index:08d}.png",
                     "source_frame_index": index, "source_image": path.name,
                     "kind": "worldmirror" if is_seed else "additional_real"})
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-images", type=Path, required=True)
    parser.add_argument("--worldmirror-dir", type=Path, required=True)
    parser.add_argument("--dense-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target-size", type=int, default=952)
    parser.add_argument("--dense-max-edge", type=int, default=0,
                        help="0 retains Stage5's identical-size preprocessing")
    parser.add_argument("--max-worldmirror-frames", type=int, default=32)
    parser.add_argument("--preview-seconds-per-image", type=float, default=0.5)
    args = parser.parse_args()
    if not 0 < args.preview_seconds_per_image <= 60:
        raise ValueError("preview interval must be in (0, 60] seconds")
    source = args.input_images.resolve()
    plan = image_plan(source, args.max_worldmirror_frames)
    for path in (args.worldmirror_dir, args.dense_dir):
        if path.exists() and any(path.iterdir()):
            raise ValueError(f"refusing to overwrite prepared images: {path}")
        path.mkdir(parents=True, exist_ok=True)
    import numpy as np
    from hyworld2.worldrecon.hyworldmirror.utils.inference_utils import (
        compute_adaptive_target_size,
        prepare_images_to_tensor,
    )
    from PIL import Image

    size = compute_adaptive_target_size([str(source / plan[0]["source_image"])], args.target_size)
    dimensions = None
    for entry in plan:
        path = source / entry["source_image"]
        entry["source_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        tensor = prepare_images_to_tensor([str(path)], target_size=size, resize_strategy="crop")[0, 0]
        pixels = tensor.permute(1, 2, 0).mul(255).round().clamp(0, 255).numpy().astype(np.uint8)
        shape = list(pixels.shape[:2])
        if dimensions is not None and dimensions != shape:
            raise ValueError(f"mixed image aspect ratios require explicit preprocessing: {path}")
        dimensions = shape
        output = args.dense_dir / entry["name"]
        if entry["kind"] == "worldmirror":
            Image.fromarray(pixels).save(args.worldmirror_dir / output.name, format="PNG")
        if args.dense_max_edge:
            from scene_frame_geometry import preserve_real_frame

            entry.update(preserve_real_frame(
                path, output, size, args.dense_max_edge,
                args.dense_dir.parent / "original", args.dense_dir.parent / "masks",
            ))
        else:
            Image.fromarray(pixels).save(output, format="PNG")
    payload = {
        "schema_version": 2, "input_kind": "images", "source_images": str(source),
        "source_video": None, "source_fps": None, "source_total_frames": len(plan),
        "source_image_count": len(plan), "total_training_frames": len(plan),
        "selection_policy": "all-source-images-no-video-filtering",
        "worldmirror_strategy": "uniform-ordered-image-seeds-only",
        "filename_order": "source-frame-index-for-colmap-sequential",
        "worldmirror_frames": [e for e in plan if e["kind"] == "worldmirror"],
        "additional_real_frames": [e for e in plan if e["kind"] == "additional_real"],
        "database_image_order": [e["name"] for e in plan],
        "preview_seconds_per_image": args.preview_seconds_per_image,
        "requested_target_size": args.target_size, "effective_target_size": size,
        "processed_height": dimensions[0], "processed_width": dimensions[1],
        "clarity_window": 0, "dense_max_frames": None,
        "dense_max_edge": args.dense_max_edge or size,
        "pixel_coordinate_policy": "explicit-worldmirror-to-dense-affine" if args.dense_max_edge else "identical",
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    print(f"Image dataset: {len(plan)}/{len(plan)} original photos retained; "
          f"{len(payload['worldmirror_frames'])} seed photos; no video extraction/deduplication.")


if __name__ == "__main__":
    main()
