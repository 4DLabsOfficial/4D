#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np
from hyworld2.worldrecon.hyworldmirror.utils.inference_utils import (
    compute_adaptive_target_size,
    prepare_images_to_tensor,
    prepare_input,
)
from PIL import Image


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Select WorldMirror video frames and materialize its exact model inputs"
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--temp-root", type=Path, required=True)
    parser.add_argument("--target-size", type=int, required=True)
    parser.add_argument("--fps", type=int, required=True)
    parser.add_argument("--min-frames", type=int, required=True)
    parser.add_argument("--max-frames", type=int, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()

    input_path = args.input.resolve()
    output_dir = args.output_dir.resolve()
    temp_root = args.temp_root.resolve()
    manifest_path = args.manifest.resolve()
    if not input_path.is_file():
        raise SystemExit(f"input video is missing: {input_path}")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise SystemExit(f"output directory is not empty: {output_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    temp_root.mkdir(parents=True, exist_ok=True)
    selected_paths, _ = prepare_input(
        str(input_path),
        target_size=args.target_size,
        fps=args.fps,
        video_strategy="new",
        min_frames=args.min_frames,
        max_frames=args.max_frames,
        temp_dir=str(temp_root),
    )
    effective_size = compute_adaptive_target_size(selected_paths, args.target_size)
    images = prepare_images_to_tensor(
        selected_paths,
        target_size=effective_size,
        resize_strategy="crop",
    )[0]

    output_paths: list[str] = []
    for index, image in enumerate(images, start=1):
        pixels = (
            image.permute(1, 2, 0)
            .mul(255.0)
            .round()
            .clamp(0, 255)
            .cpu()
            .numpy()
            .astype(np.uint8)
        )
        output_path = output_dir / f"image_{index:04d}.jpg"
        Image.fromarray(pixels, mode="RGB").save(
            output_path,
            format="JPEG",
            quality=95,
            subsampling=0,
        )
        output_paths.append(output_path.name)

    frame_cache = temp_root / f"frames_{input_path.stem}"
    selection_metadata = None
    metadata_path = frame_cache / "frame_metadata.json"
    if metadata_path.is_file():
        selection_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    if selection_metadata is None:
        raise SystemExit("WorldMirror frame-selection metadata is unavailable")
    selected_indices = [int(value) for value in selection_metadata.get("frame_indices", [])]
    if len(selected_indices) != len(output_paths):
        raise SystemExit(
            "WorldMirror frame metadata does not match the selected image count: "
            f"{len(selected_indices)} != {len(output_paths)}"
        )

    capture = cv2.VideoCapture(str(input_path))
    if not capture.isOpened():
        raise SystemExit(f"failed to probe source video: {input_path}")
    source_fps = float(capture.get(cv2.CAP_PROP_FPS) or 30.0)
    source_total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()

    frame_metrics: list[dict[str, str]] | None = None
    metrics_path = frame_cache / "frame_metrics.csv"
    if metrics_path.is_file():
        with metrics_path.open(newline="", encoding="utf-8") as handle:
            frame_metrics = list(csv.DictReader(handle))

    height, width = images.shape[-2:]
    manifest = {
        "schema_version": 1,
        "source_video": str(input_path),
        "strategy": "worldmirror-motion-aware-new",
        "fallback_fps": args.fps,
        "requested_target_size": args.target_size,
        "effective_target_size": effective_size,
        "min_frames": args.min_frames,
        "max_frames": args.max_frames,
        "selected_frame_count": len(selected_paths),
        "processed_width": width,
        "processed_height": height,
        "selected_sources": [str(Path(path).resolve()) for path in selected_paths],
        "output_images": output_paths,
        "source_fps": source_fps,
        "source_total_frames": source_total_frames,
        "worldmirror_frames": [
            {
                "name": name,
                "source_frame_index": source_index,
                "kind": "worldmirror",
            }
            for name, source_index in zip(output_paths, selected_indices, strict=True)
        ],
        "selection_metadata": selection_metadata,
        "frame_metrics": frame_metrics,
    }
    (output_dir.parent / "selection.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"Prepared {len(selected_paths)} exact WorldMirror inputs at "
        f"{width}x{height}: {output_dir}"
    )


if __name__ == "__main__":
    main()
