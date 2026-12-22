"""Budget adapter for pinned, unmodified Sharp Frames scoring and Best-N.

Only low-resolution analysis images are temporary. Exact source indices are
handed to OOOSplat, which extracts original training images at its usual size.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ooosplat_dynamic_frames import (
    TOTAL_LIMIT,
    file_sha256,
    probe,
)

# Keep the deployed profile and total_budget wire field compatible with the
# hash-locked CLI, which validates exactly 2000. The selected pool is final:
# bridgeTriggerRatio=0 disables backfill before the native budget is consulted.
PROFILE = "sharp-frames-best-n-2000-v1"
INITIAL_LIMIT = 600
UPSTREAM = "95fca3ce2e86d3f6004bf8dfa65c073ac8ced7c1"
MIN_BUFFER = 3  # Official Best-N default: intervening analysis candidates.
SOURCE_HASHES = {
    "focus_scoring.py": "40b962ea7cc8d3accab305b7fc2d1a393e204d57bbe62853959cb729d9e8b683",
    "selection_methods.py": "35022e71144c0454f6944de112fbfb9bf63fa15d2999b21b0267553c81e0a900",
}


def frame_budgets(video: dict) -> tuple[int, int]:
    # Best-N already enforces an input-frame buffer. Score the real source
    # frames, so pre-decimation cannot multiply that spacing on short videos.
    total = video["total_frames"]
    return min(total, INITIAL_LIMIT), total


def load_upstream():
    root = Path(__file__).resolve().parents[1] / "third_party/sharp-frames"
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True,
    ).strip()
    if revision != UPSTREAM:
        raise RuntimeError("unexpected Sharp Frames source revision")
    modules = {}
    for name, expected in SOURCE_HASHES.items():
        path = root / "sharp_frames" / name
        if file_sha256(path) != expected:
            raise RuntimeError(f"modified Sharp Frames implementation: {name}")
        spec = importlib.util.spec_from_file_location("pinned_sharp_" + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[name] = module
    return modules["focus_scoring.py"], modules["selection_methods.py"]


def analysis_extraction_command(source: Path, filter_path: Path, frames: Path) -> list[str]:
    # VFR synchronization may drop source frames with closely spaced timestamps.
    # Analysis indices must be a one-to-one mapping to the decoder's source n.
    return [
        "ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error",
        "-i", str(source), "-map", "0:v:0", "-an", "-sn", "-dn",
        # Numeric 0 is passthrough on both the local older FFmpeg and A100 6.1.
        "-filter_script:v", str(filter_path), "-vsync", "0",
        # PNGs are an analysis inventory, not a playback video. Give every
        # decoded frame a unique output timestamp, independent of the source
        # time base, so the image muxer cannot collapse equal timestamps.
        "-enc_time_base", "1/1",
        "-start_number", "0", str(frames / "frame_%08d.png"),
    ]


def extract_analysis_frames(source: Path, root: Path, expected_count: int) -> list[Path]:
    frames = root / "proxy"
    frames.mkdir()
    filter_path = root / "filter.ffscript"
    filter_path.write_text(
        "scale=512:512:force_original_aspect_ratio=decrease:flags=area,setpts=N/TB\n",
    )
    subprocess.run(analysis_extraction_command(source, filter_path, frames), check=True)
    paths = sorted(frames.glob("frame_*.png"))
    if len(paths) < 2:
        raise RuntimeError(f"Sharp Frames decoded too few usable source frames: {len(paths)}")
    if any(path.name != f"frame_{index:08d}.png" for index, path in enumerate(paths)):
        raise RuntimeError("Sharp Frames decoded source frame sequence is not contiguous")
    print(f"Sharp Frames decoded {len(paths)}/{expected_count} source frames "
          "with passthrough synchronization", flush=True)
    if len(paths) != expected_count:
        print(f"Sharp Frames metadata count {expected_count} differs from decoded inventory "
              f"{len(paths)}; using the actual contiguous decoded sequence", flush=True)
    return paths


def select(source: Path, destination: Path) -> dict:
    import cv2

    focus, methods = load_upstream()
    video = probe(source)
    metadata_target, expected_count = frame_budgets(video)
    destination.parent.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)  # Eight independent scoring workers, no nested pools.
    with tempfile.TemporaryDirectory(prefix="sharp-frames-", dir=destination.parent) as temporary:
        root = Path(temporary)
        print(f"Sharp Frames analysis: metadata reports {expected_count} candidates; "
              f"target up to {metadata_target}, official min_buffer={MIN_BUFFER}", flush=True)
        paths = extract_analysis_frames(source, root, expected_count)
        candidate_count = len(paths)
        candidate_indices = list(range(candidate_count))
        initial, _ = frame_budgets({**video, "total_frames": candidate_count})

        def score(path: Path) -> float:
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is None:
                raise RuntimeError(f"unreadable analysis candidate: {path.name}")
            result = float(focus.calculate_focus_score(image))
            if not math.isfinite(result) or result < 0:
                raise RuntimeError("invalid upstream focus score")
            return result

        with ThreadPoolExecutor(max_workers=8) as workers:
            scores = []
            for value in workers.map(score, paths):
                scores.append(value)
                if len(scores) % 1000 == 0 or len(scores) == candidate_count:
                    print(f"Sharp Frames scored {len(scores)}/{candidate_count}", flush=True)
        records = [
            {"index": position, "source_video": str(source),
             "source_index": source_index, "sharpnessScore": scores[position]}
            for position, source_index in enumerate(candidate_indices)
        ]
        # Use the actual upstream core and its default 0.7/0.3 weights. Short
        # videos may yield fewer images because the native spacing has priority.
        selected = methods.select_best_n_frames_core(records, initial, MIN_BUFFER)
        indices = [record["source_index"] for record in selected]
        selected_positions = {record["index"] for record in selected}
    if len(indices) != len(set(indices)) or not 2 <= len(indices) <= initial:
        raise RuntimeError("Sharp Frames returned too few, duplicate or over-budget images")
    with destination.with_suffix(".csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("candidate_position", "source_frame_index", "focus_score", "selected"))
        for position, (source_index, value) in enumerate(zip(candidate_indices, scores, strict=True)):
            writer.writerow((position, source_index, value, int(position in selected_positions)))
    manifest = {
        "profile": PROFILE,
        "source_path": str(source.resolve(strict=True)),
        "source_size_bytes": source.stat().st_size,
        "source_sha256": file_sha256(source),
        "source_video": video,
        # source_video is the original probe, which the hash-locked native
        # CLI checks as source identity. Never falsify that metadata to hide
        # the discrepancy; decoded ordinals describe the candidate inventory.
        "decoded_total_frames": candidate_count,
        "metadata_frame_count": expected_count,
        "candidate_count": candidate_count,
        "candidate_source_indices": candidate_indices,
        "initial_budget": initial,
        "total_budget": TOTAL_LIMIT,
        "effective_input_budget": len(indices),
        "bridge_backfill_enabled": False,
        "selected_source_indices": indices,
        "selected_count": len(indices),
        "selected_mean_fps": len(indices) / video["duration"],
        "selector": {
            "upstream": "https://github.com/Reflct/sharp-frames-python",
            "revision": UPSTREAM, "source_hashes": SOURCE_HASHES,
            "method": "best-n", "min_buffer": MIN_BUFFER,
            "sharpness_weight": 0.7, "distribution_weight": 0.3,
            "focus_score_method": focus.FOCUS_SCORE_METHOD,
            "analysis_long_edge": focus.ANALYSIS_LONG_EDGE,
            "analysis_workers": 8,
            "decoder_fps_mode": "passthrough",
            "decoded_candidate_count": len(paths),
            "source_frame_index_validation": "actual decoded inventory; contiguous zero-based sequence",
            "analysis_timestamp_policy": "decoded ordinal; analysis PNGs only; source video unchanged",
            "candidate_policy": "all-source-frames; no fixed-FPS pre-decimation",
            "scope": "initial selection from all decoded video frames; main-map selection follows",
        },
    }
    temporary = destination.with_name(destination.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n")
    temporary.replace(destination)
    print(f"Sharp Frames plan: {len(indices)} selected; final input budget "
          f"{len(indices)}; Bridge disabled", flush=True)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    select(args.source.resolve(strict=True), args.destination)
