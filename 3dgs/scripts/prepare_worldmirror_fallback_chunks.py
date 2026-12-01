#!/usr/bin/env python3
"""Prepare shorter overlapping WorldMirror recovery candidates.

Candidates can either cover only intervals that have already failed alignment,
or cover the complete capture in advance so their inference can overlap SfM.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, stop in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, stop])
        else:
            merged[-1][1] = max(merged[-1][1], stop)
    return [(start, stop) for start, stop in merged]


def _window_starts(
    start: int,
    stop: int,
    total: int,
    chunk_frames: int,
    overlap_frames: int,
) -> list[int]:
    if total < chunk_frames:
        return [0]
    start = max(0, min(start, total - chunk_frames))
    stop = max(start + chunk_frames, min(stop, total))
    stride = chunk_frames - overlap_frames
    starts = list(range(start, stop - chunk_frames + 1, stride))
    final_start = min(total - chunk_frames, stop - chunk_frames)
    if not starts or starts[-1] != final_start:
        starts.append(final_start)
    return starts


def _require_empty(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise SystemExit(f"output directory is not empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--primary-manifest", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--alignment-summary", type=Path)
    mode.add_argument(
        "--all-windows",
        action="store_true",
        help="materialize candidates for the complete sequence before alignment",
    )
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--chunk-frames", type=int, default=8)
    parser.add_argument("--overlap-frames", type=int, default=4)
    args = parser.parse_args()

    if args.chunk_frames < 6:
        raise SystemExit("fallback chunk size must be at least six frames")
    if not 0 <= args.overlap_frames < args.chunk_frames:
        raise SystemExit("fallback overlap is invalid")

    primary_path = args.primary_manifest.resolve()
    output_root = args.output_root.resolve()
    manifest_path = args.manifest.resolve()
    if not primary_path.is_file():
        raise SystemExit(f"required input is unavailable: {primary_path}")
    _require_empty(output_root)

    primary = json.loads(primary_path.read_text(encoding="utf-8"))
    chunks_by_index = {
        int(chunk["chunk_index"]): chunk for chunk in primary["chunks"]
    }
    selected_indices = [int(value) for value in primary["selected_frame_indices"]]
    total = len(selected_indices)
    if args.all_windows:
        skipped_indices: list[int] = []
        merged_intervals = [(0, total)]
        strategy = "complete-sequence-short-chunk-candidates"
    else:
        assert args.alignment_summary is not None
        summary_path = args.alignment_summary.resolve()
        if not summary_path.is_file():
            raise SystemExit(f"required input is unavailable: {summary_path}")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        skipped_indices = sorted(
            int(chunk["chunk_index"])
            for chunk in summary["chunks"]
            if chunk["status"] == "skipped"
        )
        intervals: list[tuple[int, int]] = []
        for chunk_index in skipped_indices:
            chunk = chunks_by_index[chunk_index]
            chunk_manifest = json.loads(
                Path(chunk["manifest"]).read_text(encoding="utf-8")
            )
            intervals.append(
                (
                    int(chunk_manifest["chunk_start_sample"]),
                    int(chunk_manifest["chunk_stop_sample"]),
                )
            )
        merged_intervals = _merge_intervals(intervals)
        strategy = "failed-interval-short-chunk-fallback"
    starts = sorted(
        {
            window_start
            for start, stop in merged_intervals
            for window_start in _window_starts(
                start,
                stop,
                total,
                args.chunk_frames,
                args.overlap_frames,
            )
        }
    )

    if primary["chunks"]:
        primary_chunk_manifest = json.loads(
            Path(primary["chunks"][0]["manifest"]).read_text(encoding="utf-8")
        )
        selected_root = Path(primary["chunks"][0]["input_dir"]).parents[2] / "selected"
        processed_width = int(primary_chunk_manifest["processed_width"])
        processed_height = int(primary_chunk_manifest["processed_height"])
    else:
        raise SystemExit("primary chunk manifest contains no chunks")

    chunks: list[dict] = []
    for chunk_number, start in enumerate(starts):
        stop = min(start + args.chunk_frames, total)
        chunk_dir = output_root / "chunks" / f"chunk_{chunk_number:03d}"
        images_dir = chunk_dir / "images"
        images_dir.mkdir(parents=True)
        entries: list[dict] = []
        for local_number, selected_number in enumerate(range(start, stop), start=1):
            name = f"image_{local_number:04d}.jpg"
            source = selected_root / f"selected_{selected_number:04d}.jpg"
            if not source.is_file():
                raise SystemExit(f"selected primary frame is unavailable: {source}")
            os.link(source, images_dir / name)
            source_frame_index = selected_indices[selected_number]
            entries.append(
                {
                    "name": name,
                    "source_frame_index": source_frame_index,
                    "source_time_seconds": source_frame_index
                    / float(primary["source_fps"]),
                    "kind": "worldmirror-fallback-chunk",
                }
            )
        chunk_manifest = {
            "schema_version": 1,
            "source_video": primary["source_video"],
            "source_fps": primary["source_fps"],
            "source_total_frames": primary["source_total_frames"],
            "sample_fps": primary["sample_fps"],
            "target_size": primary["target_size"],
            "effective_target_size": primary["effective_target_size"],
            "processed_width": processed_width,
            "processed_height": processed_height,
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
        "strategy": strategy,
        "source_video": primary["source_video"],
        "source_fps": primary["source_fps"],
        "source_total_frames": primary["source_total_frames"],
        "sample_fps": primary["sample_fps"],
        "target_size": primary["target_size"],
        "effective_target_size": primary["effective_target_size"],
        "chunk_frames": args.chunk_frames,
        "overlap_frames": args.overlap_frames,
        "selected_frame_count": total,
        "selected_frame_indices": selected_indices,
        "rejected_primary_chunks": skipped_indices,
        "fallback_intervals": merged_intervals,
        "chunks": chunks,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"Prepared {len(chunks)} fallback chunks using {strategy}",
        flush=True,
    )


if __name__ == "__main__":
    main()
