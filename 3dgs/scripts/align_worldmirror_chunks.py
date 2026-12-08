#!/usr/bin/env python3
"""Align independent WorldMirror chunks to one registered COLMAP trajectory."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _align_chunk(
    chunk: dict,
    worldmirror_root: Path,
    target_sparse: Path,
    output_root: Path,
    target_fps: float,
    min_inlier_ratio: float,
    max_target_index_distance: int,
    max_median_center_error_ratio: float,
    max_median_rotation_error_degrees: float,
    resume: bool,
) -> dict:
    chunk_index = int(chunk["chunk_index"])
    chunk_name = f"chunk_{chunk_index:03d}"
    frame_count = int(chunk["frame_count"])
    manifest_path = Path(chunk["manifest"]).resolve()
    worldmirror_dir = worldmirror_root / chunk_name
    output_ply = output_root / f"{chunk_name}.ply"
    report_path = output_root / f"{chunk_name}.json"
    log_path = output_root / "logs" / f"{chunk_name}.log"
    min_inliers = max(6, math.ceil(frame_count * min_inlier_ratio))

    if output_ply.exists() or report_path.exists():
        if (
            resume
            and output_ply.is_file()
            and output_ply.stat().st_size > 0
            and report_path.is_file()
            and report_path.stat().st_size > 0
        ):
            return json.loads(report_path.read_text(encoding="utf-8"))
        raise RuntimeError(f"refusing to overwrite alignment output: {chunk_name}")

    command = [
        sys.executable,
        str(Path(__file__).with_name("align_worldmirror_gaussians.py")),
        "--worldmirror-sparse",
        str(worldmirror_dir / "sparse/0"),
        "--worldmirror-manifest",
        str(manifest_path),
        "--worldmirror-gaussians",
        str(worldmirror_dir / "gaussians.ply"),
        "--target-sparse",
        str(target_sparse),
        "--output-gaussians",
        str(output_ply),
        "--report",
        str(report_path),
        "--target-fps",
        str(target_fps),
        "--min-inliers",
        str(min_inliers),
        "--max-target-index-distance",
        str(max_target_index_distance),
        "--max-median-center-error-ratio",
        str(max_median_center_error_ratio),
        "--max-median-rotation-error-degrees",
        str(max_median_rotation_error_degrees),
    ]
    print(
        f"[Alignment] starting {chunk_name}; minimum inliers={min_inliers}",
        flush=True,
    )
    with log_path.open("wb") as log:
        completed = subprocess.run(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if completed.returncode != 0:
        raise RuntimeError(
            f"alignment failed for {chunk_name}; see {log_path}"
        )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    print(
        f"[Alignment] completed {chunk_name}: {report['inliers']}/{frame_count} "
        f"inliers, center={100.0 * report['median_center_error_ratio']:.2f}% "
        f"rotation={report['median_rotation_error_degrees']:.2f}deg",
        flush=True,
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--worldmirror-root", type=Path, required=True)
    parser.add_argument("--target-sparse", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--target-fps", type=float, default=16.0)
    parser.add_argument("--min-inlier-ratio", type=float, default=0.75)
    parser.add_argument("--max-target-index-distance", type=int, default=2)
    parser.add_argument("--max-median-center-error-ratio", type=float, default=0.02)
    parser.add_argument(
        "--max-median-rotation-error-degrees", type=float, default=3.0
    )
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="write the summary even when every chunk is rejected",
    )
    parser.add_argument(
        "--skip-failed",
        action="store_true",
        help=(
            "record chunks that cannot be aligned and continue with the "
            "geometrically verified chunks"
        ),
    )
    args = parser.parse_args()

    manifest_path = args.manifest.resolve()
    worldmirror_root = args.worldmirror_root.resolve()
    target_sparse = args.target_sparse.resolve()
    output_root = args.output_root.resolve()
    for path in (manifest_path, worldmirror_root, target_sparse):
        if not path.exists():
            raise SystemExit(f"required input is unavailable: {path}")
    if not 0 < args.min_inlier_ratio <= 1:
        raise SystemExit("minimum inlier ratio must be in (0, 1]")
    if (
        args.target_fps <= 0
        or args.max_target_index_distance < 0
        or args.max_median_center_error_ratio <= 0
        or args.max_median_rotation_error_degrees <= 0
    ):
        raise SystemExit("target FPS, index distance, or quality limits are invalid")
    if args.workers < 1:
        raise SystemExit("workers must be positive")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    chunks = list(manifest["chunks"])
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "logs").mkdir(exist_ok=True)
    reports: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [
            (
                chunk,
                executor.submit(
                    _align_chunk,
                    chunk,
                    worldmirror_root,
                    target_sparse,
                    output_root,
                    args.target_fps,
                    args.min_inlier_ratio,
                    args.max_target_index_distance,
                    args.max_median_center_error_ratio,
                    args.max_median_rotation_error_degrees,
                    args.resume,
                ),
            )
            for chunk in chunks
        ]
        for chunk, future in futures:
            try:
                report = future.result()
            except Exception as error:
                if not args.skip_failed:
                    raise
                chunk_index = int(chunk["chunk_index"])
                print(
                    f"[Alignment] skipped chunk_{chunk_index:03d}: {error}",
                    flush=True,
                )
                reports.append(
                    {
                        "chunk_index": chunk_index,
                        "status": "skipped",
                        "reason": str(error),
                    }
                )
            else:
                reports.append(
                    {
                        "chunk_index": int(chunk["chunk_index"]),
                        "status": "aligned",
                        "inliers": report["inliers"],
                        "camera_count": report["worldmirror_cameras"],
                        "median_center_error_ratio": report[
                            "median_center_error_ratio"
                        ],
                        "median_rotation_error_degrees": report[
                            "median_rotation_error_degrees"
                        ],
                        "gaussians": report["gaussians"],
                    }
                )

    aligned_count = sum(report["status"] == "aligned" for report in reports)
    skipped_count = len(reports) - aligned_count
    summary = {
        "schema_version": 3,
        "manifest": str(manifest_path),
        "target_sparse": str(target_sparse),
        "target_fps": args.target_fps,
        "min_inlier_ratio": args.min_inlier_ratio,
        "max_target_index_distance": args.max_target_index_distance,
        "max_median_center_error_ratio": args.max_median_center_error_ratio,
        "max_median_rotation_error_degrees": (
            args.max_median_rotation_error_degrees
        ),
        "aligned_chunks": aligned_count,
        "skipped_chunks": skipped_count,
        "chunks": reports,
    }
    summary_path = output_root / "alignment_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"[Alignment] {aligned_count}/{len(chunks)} chunks aligned; "
        f"{skipped_count} skipped",
        flush=True,
    )
    if aligned_count == 0 and not args.allow_empty:
        raise SystemExit("no WorldMirror chunk passed geometric alignment")


if __name__ == "__main__":
    main()
