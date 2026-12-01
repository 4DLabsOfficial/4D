#!/usr/bin/env python3
"""Prepare WorldMirror keyframes and additional real video frames.

The first set is selected by HY-World's unmodified motion-aware selector and
fed to WorldMirror.  A second, denser set is sampled from the same video and
locally refined for clarity.  Both sets receive the exact same WorldMirror
resize/crop transform so that the predicted keyframe cameras can seed
incremental registration of the additional frames.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
from pathlib import Path

import cv2
import numpy as np
from hyworld2.worldrecon.hyworldmirror.utils.inference_utils import (
    compute_adaptive_target_size,
    prepare_images_to_tensor,
    prepare_input,
)
from PIL import Image


def _require_empty(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise SystemExit(f"output directory is not empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def _save_tensor_jpeg(image, output_path: Path) -> None:
    pixels = (
        image.permute(1, 2, 0)
        .mul(255.0)
        .round()
        .clamp(0, 255)
        .cpu()
        .numpy()
        .astype(np.uint8)
    )
    Image.fromarray(pixels, mode="RGB").save(
        output_path,
        format="JPEG",
        quality=95,
        subsampling=0,
    )


def _read_selection_metadata(selected_paths: list[str]) -> tuple[list[int], dict]:
    if not selected_paths:
        raise SystemExit("WorldMirror did not select any video frames")
    metadata_path = Path(selected_paths[0]).parent / "frame_metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        raise SystemExit(
            f"WorldMirror selection metadata is unavailable: {exc}"
        ) from exc
    indices = [int(value) for value in metadata.get("frame_indices", [])]
    if len(indices) != len(selected_paths):
        raise SystemExit(
            "WorldMirror frame metadata does not match the selected image count: "
            f"{len(indices)} != {len(selected_paths)}"
        )
    return indices, metadata


def _align_worldmirror_selection(
    selected_paths: list[str],
    selected_indices: list[int],
    frame_multiple: int,
    max_aligned_frames: int,
) -> tuple[list[str], list[int], dict]:
    """Keep uniform temporal coverage while making frame-parallel heads safe."""
    if frame_multiple < 1:
        raise ValueError("frame_multiple must be positive")
    if max_aligned_frames < 1:
        raise ValueError("max_aligned_frames must be positive")
    if len(selected_paths) != len(selected_indices):
        raise ValueError("selected paths and source indices must have equal lengths")

    original_count = len(selected_paths)
    capped_count = min(original_count, max_aligned_frames)
    aligned_count = capped_count - (capped_count % frame_multiple)
    if aligned_count < frame_multiple:
        raise ValueError(
            "WorldMirror selected too few frames for frame-parallel inference: "
            f"selected={original_count}, multiple={frame_multiple}, "
            f"max_aligned_frames={max_aligned_frames}"
        )
    if aligned_count == original_count:
        positions = list(range(original_count))
    else:
        positions = sorted(
            {
                round(value)
                for value in np.linspace(0, original_count - 1, aligned_count)
            }
        )
        if len(positions) != aligned_count:
            raise RuntimeError(
                "failed to choose a unique, uniformly distributed WorldMirror subset"
            )

    return (
        [selected_paths[position] for position in positions],
        [selected_indices[position] for position in positions],
        {
            "original_selected_frames": original_count,
            "aligned_selected_frames": aligned_count,
            "frame_multiple": frame_multiple,
            "max_aligned_frames": max_aligned_frames,
            "selected_positions": positions,
        },
    )


def _dense_targets(
    total_frames: int,
    source_fps: float,
    dense_fps: float,
    max_total_frames: int,
    selected_indices: list[int],
    clarity_window: int,
) -> list[int]:
    remaining = max(0, max_total_frames - len(selected_indices))
    if remaining == 0 or total_frames <= 0:
        return []
    step = max(1.0, source_fps / dense_fps)
    candidates = sorted(
        {
            min(total_frames - 1, round(i * step))
            for i in range(math.ceil(total_frames / step))
        }
    )
    selected = np.asarray(selected_indices, dtype=np.int64)
    candidates = [
        index
        for index in candidates
        if selected.size == 0 or int(np.min(np.abs(selected - index))) > clarity_window
    ]
    if len(candidates) > remaining:
        positions = np.linspace(0, len(candidates) - 1, remaining)
        candidates = [candidates[round(position)] for position in positions]
    return sorted(set(candidates))


def _extract_clearest_dense_frames(
    video_path: Path,
    targets: list[int],
    clarity_window: int,
    raw_dir: Path,
) -> list[tuple[int, Path, float]]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    if not targets:
        return []

    frame_to_targets: dict[int, list[int]] = {}
    for target in targets:
        for frame_index in range(
            max(0, target - clarity_window), target + clarity_window + 1
        ):
            frame_to_targets.setdefault(frame_index, []).append(target)

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise SystemExit(
            f"failed to open video for dense frame extraction: {video_path}"
        )

    best: dict[int, tuple[float, int, Path]] = {}
    last_needed = max(frame_to_targets)
    frame_index = 0
    try:
        while frame_index <= last_needed:
            ok, frame = capture.read()
            if not ok:
                break
            owners = frame_to_targets.get(frame_index)
            if owners:
                height, width = frame.shape[:2]
                scale = min(1.0, 480.0 / max(height, width))
                if scale < 1.0:
                    clarity_frame = cv2.resize(
                        frame,
                        (max(1, round(width * scale)), max(1, round(height * scale))),
                        interpolation=cv2.INTER_AREA,
                    )
                else:
                    clarity_frame = frame
                gray = cv2.cvtColor(clarity_frame, cv2.COLOR_BGR2GRAY)
                clarity = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                for target in owners:
                    previous = best.get(target)
                    if previous is None or clarity > previous[0]:
                        output_path = raw_dir / f"candidate_{target:08d}.jpg"
                        if not cv2.imwrite(
                            str(output_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 97]
                        ):
                            raise SystemExit(
                                f"failed to save extracted frame: {output_path}"
                            )
                        best[target] = (clarity, frame_index, output_path)
            frame_index += 1
    finally:
        capture.release()

    return [
        (frame_index, path, clarity)
        for clarity, frame_index, path in (
            best[target] for target in targets if target in best
        )
    ]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare 64 WorldMirror keyframes plus denser real observations"
    )
    parser.add_argument("--input-video", type=Path, required=True)
    parser.add_argument("--worldmirror-dir", type=Path, required=True)
    parser.add_argument("--dense-dir", type=Path, required=True)
    parser.add_argument("--temp-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target-size", type=int, default=952)
    parser.add_argument("--dense-max-edge", type=int, default=0)
    parser.add_argument("--min-worldmirror-frames", type=int, default=48)
    parser.add_argument("--max-worldmirror-frames", type=int, default=64)
    parser.add_argument("--dense-fps", type=float, default=4.0)
    parser.add_argument("--dense-max-frames", type=int, default=320)
    parser.add_argument("--clarity-window", type=int, default=2)
    parser.add_argument("--worldmirror-frame-multiple", type=int, default=1)
    parser.add_argument("--worldmirror-aligned-max-frames", type=int, default=64)
    args = parser.parse_args()

    video_path = args.input_video.resolve()
    worldmirror_dir = args.worldmirror_dir.resolve()
    dense_dir = args.dense_dir.resolve()
    temp_root = args.temp_root.resolve()
    manifest_path = args.manifest.resolve()

    if not video_path.is_file():
        raise SystemExit(f"input video is missing: {video_path}")
    if not 1 <= args.min_worldmirror_frames <= args.max_worldmirror_frames <= 64:
        raise SystemExit("WorldMirror frame range must satisfy 1 <= min <= max <= 64")
    if args.dense_fps <= 0:
        raise SystemExit("dense FPS must be positive")
    if args.dense_max_frames < args.max_worldmirror_frames:
        raise SystemExit(
            "dense frame cap cannot be smaller than the WorldMirror frame cap"
        )
    if args.worldmirror_frame_multiple < 1:
        raise SystemExit("WorldMirror frame multiple must be positive")
    if args.worldmirror_aligned_max_frames < args.worldmirror_frame_multiple:
        raise SystemExit(
            "WorldMirror aligned frame cap cannot be smaller than its frame multiple"
        )

    _require_empty(worldmirror_dir)
    _require_empty(dense_dir)
    temp_root.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    selected_paths, _ = prepare_input(
        str(video_path),
        target_size=args.target_size,
        fps=1,
        video_strategy="new",
        min_frames=args.min_worldmirror_frames,
        max_frames=args.max_worldmirror_frames,
        temp_dir=str(temp_root),
    )
    selected_paths = [str(Path(path).resolve()) for path in selected_paths]
    selected_indices, selection_metadata = _read_selection_metadata(selected_paths)
    try:
        selected_paths, selected_indices, gpu_alignment = _align_worldmirror_selection(
            selected_paths,
            selected_indices,
            args.worldmirror_frame_multiple,
            args.worldmirror_aligned_max_frames,
        )
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    if gpu_alignment["aligned_selected_frames"] != gpu_alignment["original_selected_frames"]:
        print(
            "Aligned WorldMirror selection from "
            f"{gpu_alignment['original_selected_frames']} to "
            f"{gpu_alignment['aligned_selected_frames']} frames "
            f"(multiple={gpu_alignment['frame_multiple']}, "
            f"cap={gpu_alignment['max_aligned_frames']})."
        )
    effective_size = compute_adaptive_target_size(selected_paths, args.target_size)
    selected_tensors = prepare_images_to_tensor(
        selected_paths,
        target_size=effective_size,
        resize_strategy="crop",
    )[0]

    worldmirror_entries: list[dict] = []
    for source_index, image, raw_path in zip(selected_indices, selected_tensors, selected_paths, strict=True):
        name = f"frame_{source_index:08d}.jpg"
        output_path = worldmirror_dir / name
        _save_tensor_jpeg(image, output_path)
        entry = {"name": name, "source_frame_index": source_index, "kind": "worldmirror"}
        if args.dense_max_edge:
            from scene_frame_geometry import preserve_real_frame

            entry.update(preserve_real_frame(
                Path(raw_path), dense_dir / name, effective_size, args.dense_max_edge,
                dense_dir.parent / "original", dense_dir.parent / "masks",
            ))
        else:
            shutil.copy2(output_path, dense_dir / name)
        worldmirror_entries.append(entry)

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise SystemExit(f"failed to probe video: {video_path}")
    source_fps = float(capture.get(cv2.CAP_PROP_FPS) or 30.0)
    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()

    targets = _dense_targets(
        total_frames,
        source_fps,
        args.dense_fps,
        args.dense_max_frames,
        selected_indices,
        args.clarity_window,
    )
    raw_dir = temp_root / f"dense_{video_path.stem}"
    dense_raw = _extract_clearest_dense_frames(
        video_path,
        targets,
        args.clarity_window,
        raw_dir,
    )

    used_indices = set(selected_indices)
    dense_entries: list[dict] = []
    for source_index, raw_path, clarity in dense_raw:
        if source_index in used_indices:
            continue
        name = f"frame_{source_index:08d}.jpg"
        entry = {
                "name": name,
                "source_frame_index": source_index,
                "kind": "additional_real",
                "clarity": clarity,
            }
        if args.dense_max_edge:
            from scene_frame_geometry import preserve_real_frame

            entry.update(preserve_real_frame(
                raw_path, dense_dir / name, effective_size, args.dense_max_edge,
                dense_dir.parent / "original", dense_dir.parent / "masks",
            ))
        else:
            image = prepare_images_to_tensor([str(raw_path)], target_size=effective_size, resize_strategy="crop")[0, 0]
            _save_tensor_jpeg(image, dense_dir / name)
        dense_entries.append(entry)
        used_indices.add(source_index)

    height, width = selected_tensors.shape[-2:]
    payload = {
        "schema_version": 1,
        "source_video": str(video_path),
        "source_fps": source_fps,
        "source_total_frames": total_frames,
        "worldmirror_strategy": "official-sparse-dis-clarity-refined",
        "requested_target_size": args.target_size,
        "effective_target_size": effective_size,
        "dense_max_edge": args.dense_max_edge or effective_size,
        "pixel_coordinate_policy": "explicit-worldmirror-to-dense-affine" if args.dense_max_edge else "identical",
        "processed_width": width,
        "processed_height": height,
        "worldmirror_min_frames": args.min_worldmirror_frames,
        "worldmirror_max_frames": args.max_worldmirror_frames,
        "worldmirror_frames": worldmirror_entries,
        "worldmirror_selection_metadata": selection_metadata,
        "worldmirror_gpu_alignment": gpu_alignment,
        "dense_fps": args.dense_fps,
        "dense_max_frames": args.dense_max_frames,
        "clarity_window": args.clarity_window,
        "additional_real_frames": dense_entries,
        "total_training_frames": len(worldmirror_entries) + len(dense_entries),
        # COLMAP's sequential matcher re-sorts by filename, not insertion order.
        # Both seed and dense filenames must sort in the same capture order.
        "filename_order": "source-frame-index-for-colmap-sequential",
        "database_image_order": [
            entry["name"]
            for entry in sorted(
                worldmirror_entries + dense_entries,
                key=lambda entry: (int(entry["source_frame_index"]), entry["name"]),
            )
        ],
    }
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        "Prepared "
        f"{len(worldmirror_entries)} WorldMirror frames and "
        f"{len(dense_entries)} additional real frames at {width}x{height}."
    )


if __name__ == "__main__":
    main()
