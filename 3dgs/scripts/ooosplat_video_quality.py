"""Opt-in, count-preserving local clarity refinement of an OOOSplat frame plan.

Reuse Stage5's Laplacian ranking, not its WorldMirror input preparation. Decode
small analysis frames with FFmpeg so rotation and source-frame numbering agree
with the actual extraction engine. No blur cutoff, frame cap, camera prior,
training-image resize, background removal or quality gate is introduced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import tempfile
import time
from pathlib import Path

PROFILE = "local-clarity-window-v1"
WINDOW = 2
ANALYSIS_LONG_EDGE = 480


def candidate_windows(indices: list[int], total: int, radius: int = WINDOW) -> list[list[int]]:
    """Partition overlapping neighborhoods; keep count, chronology and endpoints.

    Every source frame belongs to at most one candidate. Dense/all-frame input
    therefore stays unchanged, rather than silently discarding duplicate picks.
    """
    if (
        not indices
        or total < 1
        or radius < 0
        or indices != sorted(set(indices))
        or indices[0] < 0
        or indices[-1] >= total
    ):
        raise ValueError("invalid ordered source-frame inventory")
    windows = []
    for position, index in enumerate(indices):
        if position in {0, len(indices) - 1}:
            windows.append([index])
            continue
        lower = max(0, index - radius, (indices[position - 1] + index) // 2 + 1)
        upper = min(total - 1, index + radius, (index + indices[position + 1]) // 2)
        windows.append(list(range(lower, upper + 1)))
    return windows


def choose_frames(indices: list[int], windows: list[list[int]], scores: dict[int, float]) -> list[int]:
    if len(indices) != len(windows):
        raise ValueError("window count differs from the upstream plan")
    choices = []
    for index, window in zip(indices, windows):
        if index not in window or any(item not in scores for item in window):
            raise ValueError("missing candidate score")
        if any(not math.isfinite(scores[item]) or scores[item] < 0 for item in window):
            raise ValueError("invalid clarity score")
        # Equal scores keep the nominal frame; otherwise nearest, then earlier.
        choices.append(max(window, key=lambda item: (scores[item], -abs(item - index), -item)))
    if choices != sorted(set(choices)):
        raise ValueError("refinement must preserve distinct, chronological frames")
    return choices


def analysis_dimensions(video: dict) -> tuple[int, int]:
    width, height = int(video["width"]), int(video["height"])
    if width < 1 or height < 1:
        raise ValueError("invalid source dimensions")
    if int(video.get("rotation", 0)) % 180 == 90:
        width, height = height, width
    scale = min(1.0, ANALYSIS_LONG_EDGE / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def select_expression(indices: list[int]) -> str:
    # A balanced tree avoids FFmpeg expression-depth limits on long videos.
    if len(indices) == 1:
        return f"eq(n\\,{indices[0]})"
    middle = len(indices) // 2
    return f"({select_expression(indices[:middle])}+{select_expression(indices[middle:])})"


def read_timestamps(source: Path, ffprobe: str) -> list[float]:
    result = subprocess.run(
        [ffprobe, "-v", "error", "-threads", "4", "-select_streams", "v:0",
         "-show_frames", "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(source)],
        check=True, capture_output=True, text=True,
    )
    frames = json.loads(result.stdout)["frames"]
    pts = [float(frame["best_effort_timestamp_time"]) for frame in frames]
    if not pts or any(not math.isfinite(item) for item in pts):
        raise ValueError("source frames do not have valid presentation timestamps")
    if any(second < first for first, second in zip(pts, pts[1:])):
        raise ValueError("decoded presentation timestamps are not chronological")
    return [item - pts[0] for item in pts]


def score_frames(source: Path, indices: list[int], dimensions: tuple[int, int], ffmpeg: str) -> dict[int, float]:
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    width, height = dimensions
    scores = {}
    # Only analysis images are small; final extraction remains upstream FFmpeg.
    with tempfile.TemporaryDirectory(prefix="ooosplat-clarity-") as root:
        script = Path(root) / "analysis.ffscript"
        script.write_text(
            f"select='{select_expression(indices)}',scale={width}:{height}:flags=area,format=gray\n"
        )
        with tempfile.TemporaryFile() as errors:
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "4",
                "-i", str(source), "-an", "-sn", "-map", "0:v:0", "-filter_script:v", str(script),
                "-filter_threads", "1", "-vsync", "0", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
            ]
            child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
            try:
                for index in indices:
                    remaining = width * height
                    chunks = []
                    while remaining:
                        chunk = child.stdout.read(remaining)
                        if not chunk:
                            raise ValueError(f"FFmpeg did not decode analysis source frame {index}")
                        chunks.append(chunk)
                        remaining -= len(chunk)
                    gray = np.frombuffer(b"".join(chunks), dtype=np.uint8).reshape(height, width)
                    scores[index] = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                if child.stdout.read(1):
                    raise ValueError("FFmpeg decoded more frames than requested")
                status = child.wait()
                if status:
                    errors.seek(0)
                    raise RuntimeError(errors.read().decode(errors="replace")[-4000:])
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                child.stdout.close()
    return scores


def refine_plan(source: Path, request: dict, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> dict:
    started = time.monotonic()
    selected = [int(frame["sourceFrameIndex"]) for frame in request["selected_frames"]]
    candidates = [int(frame["sourceFrameIndex"]) for frame in request["candidate_frames"]]
    if selected != sorted(set(selected)) or not set(selected) <= set(candidates):
        raise ValueError("selected frames must be a distinct subset of the candidate pool")
    pts = read_timestamps(source, ffprobe)
    windows = candidate_windows(candidates, len(pts))
    analysis = sorted({item for window in windows for item in window})
    dimensions = analysis_dimensions(request["video"])
    scores = score_frames(source, analysis, dimensions, ffmpeg)
    chosen = choose_frames(candidates, windows, scores)
    mapping = dict(zip(candidates, chosen))

    def frame(index):
        return {"sourceFrameIndex": index, "timestampSeconds": pts[index]}

    selected_set = set(selected)
    records = [
        {"nominal_index": old, "chosen_index": new,
         "nominal_score": scores[old], "chosen_score": scores[new],
         "nominal_pts_seconds": pts[old], "chosen_pts_seconds": pts[new],
         "initially_selected": old in selected_set}
        for old, new in zip(candidates, chosen)
    ]
    return {
        "profile": PROFILE, "window_radius_source_frames": WINDOW,
        "source": str(source.resolve()), "decoded_source_frames": len(pts),
        "analysis_dimensions": list(dimensions), "analysis_frames": len(analysis),
        "analysis_only_resize": True, "final_resolution_changed": False,
        "blur_threshold": None, "source_frames_deleted": False,
        "selected_count_before": len(selected), "selected_count_after": len(selected),
        "candidate_count_before": len(candidates), "candidate_count_after": len(chosen),
        "selected_frames": [frame(mapping[index]) for index in selected],
        "candidate_frames": [frame(index) for index in chosen], "decisions": records,
        "changed_initial_frames": sum(mapping[index] != index for index in selected),
        "seconds": time.monotonic() - started,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    request_bytes = args.request.read_bytes()
    identity = {
        "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
        "helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    digest = hashlib.sha256()
    with args.input.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    identity["input_sha256"] = digest.hexdigest()
    if args.output.exists():
        prior = json.loads(args.output.read_text())
        if prior.get("identity") != identity or prior.get("profile") != PROFILE:
            raise ValueError("previous frame-selection receipt describes different input/options/code")
        print("Reusing verified, completed local clarity receipt; no repeated video analysis", flush=True)
        return
    result = refine_plan(args.input, json.loads(request_bytes), args.ffmpeg, args.ffprobe)
    result["identity"] = identity
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Clarity refinement: {result['changed_initial_frames']}/{result['selected_count_after']} "
          f"initial frames changed; count and source chronology retained; {result['seconds']:.3f}s", flush=True)


if __name__ == "__main__":
    main()
