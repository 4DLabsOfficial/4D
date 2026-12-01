"""Experiment-only motion/clarity selection before OOOSplat decodes training frames.

The low-resolution proxy is disposable.  The manifest contains exact source
frame indices; the patched private CLI extracts those indices from the original
video at its normal training resolution.  No proxy image enters reconstruction.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

from ooosplat_large import ANALYSIS_PYTHON

PROFILE = "motion-budget-2000-v1"
INITIAL_LIMIT = 1800
TOTAL_LIMIT = 2000
CANDIDATE_FPS = 12.0


def uniform_indices(total_frames: int, count: int) -> list[int]:
    if not 1 <= count <= total_frames:
        raise ValueError("invalid uniform frame count")
    return list(dict.fromkeys((position * total_frames) // count for position in range(count)))


def balanced_expression(indices: list[int]) -> str:
    if not indices:
        return "0"
    if len(indices) == 1:
        return f"eq(n\\,{indices[0]})"
    middle = len(indices) // 2
    pivot = indices[middle]
    return (
        f"if(eq(n\\,{pivot})\\,1\\,if(lt(n\\,{pivot})\\,"
        f"{balanced_expression(indices[:middle])}\\,"
        f"{balanced_expression(indices[middle + 1:])}))"
    )


def probe(source: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=nb_frames,avg_frame_rate,r_frame_rate:format=duration",
         "-of", "json", str(source)],
        check=True, capture_output=True, text=True,
    )
    payload = json.loads(result.stdout)
    stream = payload["streams"][0]
    duration = float(payload["format"]["duration"])
    rate = stream.get("avg_frame_rate") or stream["r_frame_rate"]
    numerator, denominator = (int(value) for value in rate.split("/"))
    fps = numerator / denominator
    total = int(stream.get("nb_frames") or round(duration * fps))
    if not math.isfinite(duration) or duration <= 0 or not 0 < fps <= 1000 or total < 2:
        raise ValueError("invalid source video metadata")
    return {"duration": duration, "fps": fps, "total_frames": total}


def budgets(video: dict) -> tuple[int, int]:
    total = video["total_frames"]
    # 12 FPS is only the low-resolution analysis pool, not a training rate.
    # The optical-flow/clarity selector decides how many images to retain for
    # both short and long videos; there is no duration * 8 FPS target.
    candidate = min(total, max(2, round(video["duration"] * CANDIDATE_FPS)))
    initial = min(candidate, INITIAL_LIMIT)
    return initial, candidate


def file_sha256(source: Path) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def select(source: Path, destination: Path) -> dict:
    video = probe(source)
    initial, candidate_count = budgets(video)
    candidate_indices = uniform_indices(video["total_frames"], candidate_count)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dynamic-frames-", dir=destination.parent) as temporary:
        temporary_path = Path(temporary)
        frames = temporary_path / "proxy"
        frames.mkdir()
        filter_path = temporary_path / "filter.ffscript"
        filter_path.write_text(
            f"select='{balanced_expression(candidate_indices)}',"
            "scale=448:448:force_original_aspect_ratio=decrease:force_divisible_by=2\n",
            encoding="utf-8",
        )
        print(f"Dynamic frame analysis: {candidate_count} low-resolution candidates, "
              f"initial budget {initial}, final cap {TOTAL_LIMIT}", flush=True)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error",
             "-i", str(source), "-filter_script:v", str(filter_path),
             "-vsync", "vfr", "-q:v", "5", "-start_number", "0",
             str(frames / "frame_%08d.jpg")],
            check=True,
        )
        names = sorted(path.name for path in frames.glob("frame_*.jpg"))
        if len(names) != len(candidate_indices):
            raise RuntimeError(
                f"proxy decoder produced {len(names)} of {len(candidate_indices)} frames"
            )
        order = temporary_path / "order.json"
        order.write_text(json.dumps({"input_kind": "images", "database_image_order": names}))
        selection = temporary_path / "selection.json"
        subprocess.run(
            [ANALYSIS_PYTHON, str(Path(__file__).with_name("select_sfm_keyframes.py")),
             "--input-dir", str(frames), "--output-dir", str(temporary_path / "selected"),
             "--manifest", str(selection), "--metrics-csv", str(destination.with_suffix(".csv")),
             "--order-manifest", str(order), "--max-frames", str(initial),
             "--min-frames", str(min(30, initial)), "--analysis-long-edge", "448"],
            check=True,
        )
        chosen = json.loads(selection.read_text())["selected_files"]
        positions = {name: position for position, name in enumerate(names)}
        indices = sorted(candidate_indices[positions[name]] for name in chosen)
    if len(indices) != len(set(indices)) or not 2 <= len(indices) <= initial:
        raise RuntimeError("adaptive selector returned invalid or duplicate source indices")
    manifest = {
        "profile": PROFILE,
        "source_path": str(source.resolve(strict=True)),
        "source_size_bytes": source.stat().st_size,
        "source_sha256": file_sha256(source),
        "source_video": video,
        "candidate_count": candidate_count,
        "candidate_source_indices": candidate_indices,
        "initial_budget": initial,
        "total_budget": TOTAL_LIMIT,
        "selected_source_indices": indices,
        "selected_count": len(indices),
        "selected_mean_fps": len(indices) / video["duration"],
    }
    temporary = destination.with_name(destination.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    print(f"Dynamic frame plan: {len(indices)} selected, "
          f"{max(0, min(TOTAL_LIMIT, candidate_count) - len(indices))} rescue slots", flush=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    select(args.source.resolve(strict=True), args.destination)


if __name__ == "__main__":
    main()
