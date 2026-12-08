#!/usr/bin/env python3
"""Prepare temporally continuous, overlapping WorldMirror image chunks.

Long videos must not be collapsed into one sparse set of distant frames: doing
so removes the adjacent-view overlap that WorldMirror needs for a stable camera
trajectory.  This tool samples the complete video at a fixed temporal rate,
chooses the sharpest source frame in a small window around every sample, and
materializes overlapping chunks with exact source-frame metadata.
"""

from __future__ import annotations

import argparse
import json
import os
from itertools import pairwise
from pathlib import Path

import cv2
import numpy as np
from hyworld2.worldrecon.hyworldmirror.utils.inference_utils import (
    compute_adaptive_target_size,
    prepare_images_to_tensor,
)
from PIL import Image


def _require_empty(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise SystemExit(f"output directory is not empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def _probe_video(path: Path) -> tuple[float, int]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise SystemExit(f"failed to open video: {path}")
    source_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    if source_fps <= 0 or total_frames <= 0:
        raise SystemExit(
            f"invalid video metadata: fps={source_fps}, frames={total_frames}"
        )
    return source_fps, total_frames


def _sharpness_scores(path: Path, total_frames: int) -> np.ndarray:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise SystemExit(f"failed to open video for sharpness analysis: {path}")
    scores = np.full(total_frames, -np.inf, dtype=np.float64)
    index = 0
    try:
        while index < total_frames:
            ok, frame = capture.read()
            if not ok:
                break
            height, width = frame.shape[:2]
            scale = min(1.0, 480.0 / max(height, width))
            if scale < 1.0:
                frame = cv2.resize(
                    frame,
                    (max(1, round(width * scale)), max(1, round(height * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            scores[index] = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            index += 1
    finally:
        capture.release()
    if index < total_frames:
        scores = scores[:index]
    if not np.isfinite(scores).any():
        raise SystemExit("video contains no decodable frames")
    return scores


def _sample_indices(
    scores: np.ndarray,
    source_fps: float,
    sample_fps: float,
    clarity_window: int,
) -> list[int]:
    step = source_fps / sample_fps
    targets = sorted(
        {
            min(len(scores) - 1, round(sample_number * step))
            for sample_number in range(int(np.ceil(len(scores) / step)))
        }
    )
    selected: list[int] = []
    used: set[int] = set()
    for target in targets:
        candidates = range(
            max(0, target - clarity_window),
            min(len(scores), target + clarity_window + 1),
        )
        ordered = sorted(candidates, key=lambda index: (-scores[index], index))
        chosen = next(
            (
                index
                for index in ordered
                if index not in used and (not selected or index > selected[-1])
            ),
            None,
        )
        if chosen is None:
            chosen = next(
                (index for index in candidates if not selected or index > selected[-1]),
                None,
            )
        if chosen is None:
            continue
        selected.append(chosen)
        used.add(chosen)
    return selected


def _chunk_starts(frame_count: int, chunk_frames: int, overlap_frames: int) -> list[int]:
    if frame_count <= chunk_frames:
        return [0]
    stride = chunk_frames - overlap_frames
    starts = list(range(0, frame_count - chunk_frames + 1, stride))
    final_start = frame_count - chunk_frames
    if starts[-1] != final_start:
        starts.append(final_start)
    if starts[0] != 0 or starts[-1] + chunk_frames != frame_count:
        raise RuntimeError("chunk layout does not cover both ends of the sequence")
    if any(
        current >= previous + chunk_frames
        for previous, current in pairwise(starts)
    ):
        raise RuntimeError("chunk layout contains a gap or lacks overlap")
    return starts


def _extract_selected(path: Path, indices: list[int], raw_dir: Path) -> list[Path]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    requested = set(indices)
    outputs: dict[int, Path] = {}
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise SystemExit(f"failed to reopen video for extraction: {path}")
    index = 0
    try:
        while requested:
            ok, frame = capture.read()
            if not ok:
                break
            if index in requested:
                output = raw_dir / f"source_{index:08d}.png"
                if not cv2.imwrite(str(output), frame):
                    raise SystemExit(f"failed to write extracted frame: {output}")
                outputs[index] = output
                requested.remove(index)
            index += 1
    finally:
        capture.release()
    if requested:
        raise SystemExit(f"failed to decode selected source frames: {sorted(requested)}")
    return [outputs[index] for index in indices]


def _save_tensor_jpeg(image, output: Path) -> None:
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
        output,
        format="JPEG",
        quality=95,
        subsampling=0,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target-size", type=int, default=952)
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--chunk-frames", type=int, default=16)
    parser.add_argument("--overlap-frames", type=int, default=4)
    parser.add_argument("--clarity-window", type=int, default=2)
    parser.add_argument("--preprocess-batch-size", type=int, default=8)
    args = parser.parse_args()

    input_path = args.input.resolve()
    output_root = args.output_root.resolve()
    manifest_path = args.manifest.resolve()
    if not input_path.is_file():
        raise SystemExit(f"input video is missing: {input_path}")
    if args.target_size < 64 or args.sample_fps <= 0:
        raise SystemExit("target size and sample FPS must be positive")
    if args.chunk_frames < 8:
        raise SystemExit("chunk size must be at least eight frames")
    if not 0 <= args.overlap_frames < args.chunk_frames:
        raise SystemExit("overlap must be non-negative and smaller than the chunk")
    if args.clarity_window < 0 or args.preprocess_batch_size < 1:
        raise SystemExit("clarity window and preprocess batch size are invalid")
    _require_empty(output_root)

    source_fps, total_frames = _probe_video(input_path)
    scores = _sharpness_scores(input_path, total_frames)
    selected_indices = _sample_indices(
        scores, source_fps, args.sample_fps, args.clarity_window
    )
    if len(selected_indices) < 8:
        raise SystemExit(f"too few sampled frames: {len(selected_indices)}")

    raw_paths = _extract_selected(input_path, selected_indices, output_root / "raw")
    effective_size = compute_adaptive_target_size(
        [str(path) for path in raw_paths], args.target_size
    )
    selected_dir = output_root / "selected"
    selected_dir.mkdir()
    processed_paths: list[Path] = []
    processed_shape: tuple[int, int] | None = None
    for batch_start in range(0, len(raw_paths), args.preprocess_batch_size):
        batch_paths = raw_paths[batch_start : batch_start + args.preprocess_batch_size]
        images = prepare_images_to_tensor(
            [str(path) for path in batch_paths],
            target_size=effective_size,
            resize_strategy="crop",
        )[0]
        for offset, image in enumerate(images):
            selected_number = batch_start + offset
            output = selected_dir / f"selected_{selected_number:04d}.jpg"
            _save_tensor_jpeg(image, output)
            processed_paths.append(output)
            processed_shape = (int(image.shape[-1]), int(image.shape[-2]))

    if processed_shape is None:
        raise SystemExit("WorldMirror preprocessing produced no images")

    starts = _chunk_starts(
        len(selected_indices), args.chunk_frames, args.overlap_frames
    )
    chunks: list[dict] = []
    for chunk_number, start in enumerate(starts):
        stop = min(start + args.chunk_frames, len(selected_indices))
        chunk_dir = output_root / "chunks" / f"chunk_{chunk_number:03d}"
        images_dir = chunk_dir / "images"
        images_dir.mkdir(parents=True)
        entries: list[dict] = []
        for local_number, selected_number in enumerate(range(start, stop), start=1):
            name = f"image_{local_number:04d}.jpg"
            os.link(processed_paths[selected_number], images_dir / name)
            entries.append(
                {
                    "name": name,
                    "source_frame_index": selected_indices[selected_number],
                    "source_time_seconds": selected_indices[selected_number]
                    / source_fps,
                    "sharpness": float(scores[selected_indices[selected_number]]),
                    "kind": "worldmirror-chunk",
                }
            )
        chunk_manifest = {
            "schema_version": 1,
            "source_video": str(input_path),
            "source_fps": source_fps,
            "source_total_frames": len(scores),
            "sample_fps": args.sample_fps,
            "target_size": args.target_size,
            "effective_target_size": effective_size,
            "processed_width": processed_shape[0],
            "processed_height": processed_shape[1],
            "chunk_index": chunk_number,
            "chunk_start_sample": start,
            "chunk_stop_sample": stop,
            "worldmirror_frames": entries,
        }
        chunk_manifest_path = chunk_dir / "manifest.json"
        chunk_manifest_path.write_text(
            json.dumps(chunk_manifest, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        chunks.append(
            {
                "chunk_index": chunk_number,
                "input_dir": str(images_dir),
                "manifest": str(chunk_manifest_path),
                "frame_count": len(entries),
                "start_time_seconds": entries[0]["source_time_seconds"],
                "stop_time_seconds": entries[-1]["source_time_seconds"],
            }
        )

    manifest = {
        "schema_version": 1,
        "strategy": "continuous-clarity-overlapping-chunks",
        "source_video": str(input_path),
        "source_fps": source_fps,
        "source_total_frames": len(scores),
        "sample_fps": args.sample_fps,
        "target_size": args.target_size,
        "effective_target_size": effective_size,
        "chunk_frames": args.chunk_frames,
        "overlap_frames": args.overlap_frames,
        "clarity_window": args.clarity_window,
        "selected_frame_count": len(selected_indices),
        "selected_frame_indices": selected_indices,
        "chunks": chunks,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"Prepared {len(selected_indices)} continuous samples in {len(chunks)} "
        f"overlapping chunks at {processed_shape[0]}x{processed_shape[1]}"
    )


if __name__ == "__main__":
    main()
