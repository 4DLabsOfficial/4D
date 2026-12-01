#!/usr/bin/env python3
"""Select precomputed short WorldMirror chunks for rejected primary intervals."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, stop in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, stop])
        else:
            merged[-1][1] = max(merged[-1][1], stop)
    return [(start, stop) for start, stop in merged]


def overlaps(chunk: dict, intervals: list[tuple[int, int]]) -> bool:
    manifest = json.loads(Path(chunk["manifest"]).read_text(encoding="utf-8"))
    start = int(manifest["chunk_start_sample"])
    stop = int(manifest["chunk_stop_sample"])
    return any(start < interval_stop and stop > interval_start for interval_start, interval_stop in intervals)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--primary-manifest", type=Path, required=True)
    parser.add_argument("--alignment-summary", type=Path, required=True)
    parser.add_argument("--candidate-manifest", type=Path, required=True)
    parser.add_argument("--output-manifest", type=Path, required=True)
    args = parser.parse_args()

    primary_path = args.primary_manifest.resolve()
    summary_path = args.alignment_summary.resolve()
    candidate_path = args.candidate_manifest.resolve()
    output_path = args.output_manifest.resolve()
    for path in (primary_path, summary_path, candidate_path):
        if not path.is_file():
            raise SystemExit(f"required input is unavailable: {path}")
    if output_path.exists():
        raise SystemExit(f"refusing to overwrite fallback selection: {output_path}")

    primary = json.loads(primary_path.read_text(encoding="utf-8"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    candidates = json.loads(candidate_path.read_text(encoding="utf-8"))
    primary_by_index = {
        int(chunk["chunk_index"]): chunk for chunk in primary["chunks"]
    }
    rejected_indices = sorted(
        int(chunk["chunk_index"])
        for chunk in summary["chunks"]
        if chunk["status"] == "skipped"
    )
    intervals: list[tuple[int, int]] = []
    for chunk_index in rejected_indices:
        chunk_manifest = json.loads(
            Path(primary_by_index[chunk_index]["manifest"]).read_text(encoding="utf-8")
        )
        intervals.append(
            (
                int(chunk_manifest["chunk_start_sample"]),
                int(chunk_manifest["chunk_stop_sample"]),
            )
        )
    merged_intervals = merge_intervals(intervals)
    selected = [
        chunk for chunk in candidates["chunks"] if overlaps(chunk, merged_intervals)
    ]
    output = {
        **candidates,
        "strategy": "precomputed-candidates-for-failed-primary-intervals",
        "rejected_primary_chunks": rejected_indices,
        "fallback_intervals": merged_intervals,
        "chunks": selected,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"Selected {len(selected)}/{len(candidates['chunks'])} precomputed "
        f"fallback chunks for {len(rejected_indices)} rejected primary chunks",
        flush=True,
    )


if __name__ == "__main__":
    main()
