"""Budgeted video-to-ordered-photo adapter for experimental recapture.

Reuse main's pinned Sharp Frames scoring/Best-N. The native core receives an
explicit ordered photo ZIP, never a forged video frame plan. Preserve original
decoded indices and nominal timestamps in a separate provenance manifest.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import itertools
import json
import math
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_FRAMES = 300


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def budget(total: int, maximum: int) -> int:
    if type(maximum) is not int or not 2 <= maximum <= MAX_FRAMES:
        raise ValueError(f"recapture maximum must be an integer from 2 through {MAX_FRAMES}")
    if type(total) is not int or total < 2:
        raise ValueError("too few decoded video frames")
    return min(total, maximum)


def load_main_helper(scripts: Path):
    path = scripts.resolve(strict=True) / "ooosplat_sharp_frames.py"
    spec = importlib.util.spec_from_file_location("recapture_main_sharp_frames", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    if module.UPSTREAM != "95fca3ce2e86d3f6004bf8dfa65c073ac8ced7c1":
        raise ValueError("unexpected main Sharp Frames revision")
    return module


def validate_indices(indices: list[int], total: int, maximum: int) -> None:
    if not 2 <= len(indices) <= budget(total, maximum):
        raise ValueError("too few or over-budget selected frames")
    if any(type(value) is not int or value < 0 or value >= total for value in indices):
        raise ValueError("invalid decoded frame index")
    if any(b <= a for a, b in itertools.pairwise(indices)):
        raise ValueError("selected source indices must be unique and chronological")


def extraction_command(source: Path, script: Path, destination: Path) -> list[str]:
    # The native RGB-video path also writes JPEG quality 2. No scaling,
    # sharpening, masks, color edits or video re-encoding are introduced.
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-filter_script:v",
        str(script),
        "-vsync",
        "0",
        "-enc_time_base",
        "1/1",
        "-q:v",
        "2",
        "-start_number",
        "0",
        "-n",
        str(destination / "frame_%010d.jpg"),
    ]


def prepare(
    source: Path, output: Path, scripts: Path, maximum: int = MAX_FRAMES
) -> dict:
    import cv2
    from PIL import Image

    budget(2, maximum)
    source = source.resolve(strict=True)
    source_sha = digest(source)
    receipt = output / "manifest.json"
    if receipt.exists():
        prior = json.loads(receipt.read_text())
        if prior["source_sha256"] != source_sha or prior["maximum_frames"] != maximum:
            raise ValueError("existing preparation belongs to another video or budget")
        if digest(output / "images.zip") != prior["archive_sha256"]:
            raise ValueError("existing prepared archive changed")
        for record in prior["images"]:
            if digest(output / "images" / record["filename"]) != record["sha256"]:
                raise ValueError("existing selected image changed")
        return prior
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    main = load_main_helper(scripts)
    focus, methods = main.load_upstream()  # Verifies actual upstream source hashes.
    probe = main.probe(source)
    cv2.setNumThreads(1)
    with tempfile.TemporaryDirectory(prefix="analysis-", dir=output) as temporary:
        frames = main.extract_analysis_frames(
            source, Path(temporary), probe["total_frames"]
        )

        def score(path):
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError("unreadable Sharp Frames proxy")
            value = float(focus.calculate_focus_score(image))
            if not math.isfinite(value) or value < 0:
                raise ValueError("invalid pinned focus score")
            return value

        with ThreadPoolExecutor(max_workers=8) as workers:
            scores = list(workers.map(score, frames))
        candidates = [
            {
                "index": i,
                "source_index": i,
                "source_video": str(source),
                "sharpnessScore": value,
            }
            for i, value in enumerate(scores)
        ]
        selected = methods.select_best_n_frames_core(
            candidates, budget(len(frames), maximum), main.MIN_BUFFER
        )
        indices = [record["source_index"] for record in selected]
        validate_indices(indices, len(frames), maximum)
        selected_set = set(indices)
        with (output / "scores.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["decoded_source_index", "sharpness_score", "selected"])
            writer.writerows(
                (i, value, int(i in selected_set)) for i, value in enumerate(scores)
            )
        decoded_total = len(frames)
    # balanced_expression is already used by main; same decoder n inventory.
    script = output / "selection.ffscript"
    from ooosplat_dynamic_frames import balanced_expression

    script.write_text(f"select='{balanced_expression(indices)}',setpts=N/TB\n")
    exported = output / "decoded-images"
    exported.mkdir()
    subprocess.run(extraction_command(source, script, exported), check=True)
    paths = sorted(exported.glob("*.jpg"))
    if len(paths) != len(indices):
        raise ValueError("exported images do not match selected decoded source indices")
    images = output / "images"
    images.mkdir()
    records = []
    for number, (path, index) in enumerate(zip(paths, indices)):
        if path.name != f"frame_{number:010d}.jpg":
            raise ValueError("exported image sequence is not contiguous")
        target = images / f"frame_{index:010d}.jpg"
        path.rename(target)  # Separate directory prevents ordinal/name collisions.
        with Image.open(target) as image:
            width, height = image.size
            image.verify()
        records.append(
            {
                "filename": target.name,
                "source_frame_index": index,
                "nominal_timestamp_seconds": index / probe["fps"],
                "width": width,
                "height": height,
                "bytes": target.stat().st_size,
                "sha256": digest(target),
            }
        )
    exported.rmdir()
    if digest(source) != source_sha:
        raise ValueError("original video changed during preparation")
    archive = output / "images.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_STORED) as bundle:
        for record in records:
            bundle.write(images / record["filename"], record["filename"])
    bins = [0] * 12
    for index in indices:
        bins[min(11, index * 12 // decoded_total)] += 1
    manifest = {
        "version": 1,
        "method": "sharp-frames-best-n",
        "maximum_frames": maximum,
        "selected_count": len(records),
        "candidate_count": decoded_total,
        "source": str(source),
        "source_sha256": source_sha,
        "source_bytes": source.stat().st_size,
        "original_probe": probe,
        "decoded_inventory_is_authoritative": True,
        "main_helper_sha256": digest(scripts / "ooosplat_sharp_frames.py"),
        "selector_revision": main.UPSTREAM,
        "selector_source_hashes": main.SOURCE_HASHES,
        "min_buffer": main.MIN_BUFFER,
        "sharpness_weight": 0.7,
        "distribution_weight": 0.3,
        "twelve_temporal_bins": bins,
        "images": records,
        "archive": str(archive),
        "archive_sha256": digest(archive),
        "preparation_seconds": time.monotonic() - started,
        "native_input_type": "ordered_images",
        "original_input_type": "video",
        "nominal_timestamps_not_exact_pts": True,
        "original_video_unchanged": True,
        "default_main_selection_unchanged": True,
        "bridge_backfill_enabled": False,
        "note": "Original decoded source frames exported at source size. Native photo sequence receives explicit chronological order; no forged native video plan.",
    }
    receipt.write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        json.dumps(
            {
                key: manifest[key]
                for key in [
                    "selected_count",
                    "candidate_count",
                    "twelve_temporal_bins",
                    "preparation_seconds",
                ]
            }
        ),
        flush=True,
    )
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--main-scripts", type=Path, default=Path(__file__).resolve().parent
    )
    parser.add_argument("--max-frames", type=int, default=MAX_FRAMES)
    args = parser.parse_args()
    prepare(args.source, args.output, args.main_scripts, args.max_frames)


if __name__ == "__main__":
    main()
