"""Keep sparse rendered observations on the input video's presentation timeline."""

from __future__ import annotations

import bisect
import json
import math
import re
import subprocess
from pathlib import Path


def source_timeline(names: list[str], manifest: Path, video: Path | None = None) -> dict:
    data = json.loads(manifest.read_text())
    image_input = data.get("input_kind") == "images"
    fps = 1.0 / float(data.get("preview_seconds_per_image", 0.5)) if image_input else float(data["source_fps"])
    total = int(data["source_total_frames"])
    if not math.isfinite(fps) or fps <= 0 or total < 1:
        raise ValueError("invalid source video frame rate/count")
    lookup = {
        entry["name"]: int(entry["source_frame_index"])
        for key in ("worldmirror_frames", "additional_real_frames")
        for entry in data.get(key, [])
    }
    indices = []
    for name in names:
        index = lookup.get(name)
        if index is None:
            match = re.search(r"frame_(\d+)", name)
            if match is None:
                raise ValueError(f"no source timestamp mapping for {name}")
            index = int(match.group(1))
        if not 0 <= index < total:
            raise ValueError(f"source frame index outside video: {name}: {index}")
        indices.append(index)
    times = [index / fps for index in indices]
    duration = total / fps
    method = "ordered_image_slideshow_not_capture_time" if image_input else "source_frame_index_and_fps"
    if image_input and video is not None:
        raise ValueError("image datasets must not use a synthetic video's timestamps")
    if video is not None:
        probe = json.loads(subprocess.check_output([
            # ffprobe defaults to a single decoder thread. Bound CPU parallelism
            # for high-resolution phones while retaining decoded-frame PTS (not
            # packet DTS, constant-FPS guesses, or skipped/reordered observations).
            "ffprobe", "-v", "error", "-threads", "8",
            "-select_streams", "v:0", "-show_frames",
            "-show_entries", "frame=best_effort_timestamp_time,pkt_duration_time,duration_time",
            "-of", "json", str(video),
        ], text=True))
        frames = probe["frames"]
        pts = [float(frame["best_effort_timestamp_time"]) for frame in frames]
        # Container/CV frame counts can be rounded (e.g. 1987 versus 1986
        # decoded frames). Actual presentation timestamps are authoritative;
        # only reject a camera that cannot be mapped to a decoded source frame.
        if not pts or max(indices) >= len(pts):
            raise ValueError("a registered camera has no decoded source timestamp")
        origin = pts[0]
        times = [pts[index] - origin for index in indices]
        last_duration = float(frames[-1].get("duration_time") or
                              frames[-1].get("pkt_duration_time") or 1 / fps)
        duration = pts[-1] - origin + last_duration
        method = "source_video_presentation_timestamps"
    return {"source_times_seconds": times, "duration_seconds": duration,
            "method": method, "gap_policy": "hold_previous_registered_view",
            "boundary_policy": "hold_first_and_last_registered_views"}


def presentation_counts(times: list[float], duration: float, fps: float) -> list[int]:
    """Zero-order hold: retain time gaps, never invent cameras across missing geometry."""
    if not times or not math.isfinite(duration) or duration <= 0:
        raise ValueError("empty or invalid source timeline")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("output fps must be positive and finite")
    if any(not math.isfinite(t) or t < 0 or t >= duration for t in times):
        raise ValueError("invalid camera timestamp")
    if times != sorted(times):
        raise ValueError("cameras must be in source chronological order")
    counts = [0] * len(times)
    for tick in range(math.ceil(duration * fps - 1e-9)):
        index = max(0, bisect.bisect_right(times, tick / fps + 1e-9) - 1)
        counts[index] += 1
    return counts
