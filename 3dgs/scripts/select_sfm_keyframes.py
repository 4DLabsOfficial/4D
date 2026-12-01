#!/usr/bin/env python3
"""Select video/photo keyframes while preserving ordered SfM coverage.

The selector analyses a dense candidate stream. It keeps more frames when
robust background optical flow is large, fewer frames when the camera barely
moves, and inserts both sides of a weak-tracking transition. A maximum temporal
gap protects incremental SfM from disconnected tracks caused by sparse mechanical
sampling.
Photo collections have no FPS: their index-gap bound is made feasible for the
bounded main map and protected seeds, without discarding any source photograph.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import shutil
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

ALGORITHM_VERSION = "adaptive-optical-flow-bridge-v2-budget-feasible"
IMAGE_ALGORITHM_VERSION = "adaptive-image-optical-flow-budget-feasible-v1"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


@dataclass(frozen=True)
class TransitionMetric:
    destination: int
    motion_ratio: float
    track_ratio: float
    tracked_points: int
    inlier_points: int


def quantile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1.0 - weight) + ordered[upper] * weight)


def ensure_minimum_coverage(
    selected: set[int],
    reasons: dict[int, str],
    sharpness: Sequence[float],
    minimum: int,
) -> None:
    target = min(minimum, len(sharpness))
    maximum_sharpness = max(sharpness, default=1.0) or 1.0
    while len(selected) < target:
        choices = [index for index in range(len(sharpness)) if index not in selected]
        if not choices:
            break
        choice = max(
            choices,
            key=lambda index: (
                min(abs(index - kept) for kept in selected)
                * (1.0 + 0.05 * sharpness[index] / maximum_sharpness),
                sharpness[index],
            ),
        )
        selected.add(choice)
        reasons[choice] = "minimum-coverage"


def minimum_keyframe_count(count: int, protected: set[int], maximum_gap: int) -> int:
    """Integer feasibility, not a promise of visual overlap or SfM registration."""
    if count < 2 or maximum_gap < 1:
        raise ValueError("invalid candidate count or keyframe gap")
    if any(index < 0 or index >= count for index in protected):
        raise ValueError("protected keyframe outside candidate range")
    anchors = sorted(protected | {0, count - 1})
    return 1 + sum(math.ceil((b - a) / maximum_gap) for a, b in pairwise(anchors))


def plan_keyframe_gap(
    count: int,
    *,
    protected: set[int],
    input_kind: str,
    maximum: int | None,
    analysis_fps: float,
    min_output_fps: float,
) -> tuple[int, int]:
    """Preflight budget before expensive optical flow.

    Video retains the existing hard temporal floor. Photos keep the historical
    preferred index gap of three when feasible, otherwise choose the smallest
    feasible gap. Photo gaps never depend on the CLI's legacy video FPS defaults.
    The cap, endpoints, and WorldMirror seeds remain hard constraints.
    """
    if maximum is not None and maximum < 2:
        raise ValueError("maximum frame count must be at least two")
    budget = min(count, maximum) if maximum is not None else count
    if input_kind == "video":
        if (not math.isfinite(analysis_fps) or not math.isfinite(min_output_fps)
                or analysis_fps <= 0 or min_output_fps <= 0 or min_output_fps > analysis_fps):
            raise ValueError("frame-rate bounds are invalid")
        gap = math.ceil(analysis_fps / min_output_fps)
    elif input_kind == "images":
        # Validate all anchors before binary search; never relax protected seeds.
        minimum_keyframe_count(count, protected, 3)
        if len(protected | {0, count - 1}) > budget:
            raise ValueError(
                "infeasible keyframe budget: protected seeds and endpoints "
                f"exceed cap {budget}"
            )
        lower, upper = 3, max(3, count - 1)
        while lower < upper:
            middle = (lower + upper) // 2
            if minimum_keyframe_count(count, protected, middle) <= budget:
                upper = middle
            else:
                lower = middle + 1
        gap = lower
    else:
        raise ValueError(f"unsupported input kind: {input_kind}")
    minimum = minimum_keyframe_count(count, protected, gap)
    if minimum > budget:
        raise ValueError(
            f"infeasible keyframe budget: need at least {minimum} frames with "
            f"protected seeds and maximum gap {gap}, cap is {budget}"
        )
    return gap, minimum


def budgeted_keyframe_path(
    sharpness: Sequence[float],
    transitions: Sequence[TransitionMetric],
    reasons: dict[int, str],
    *,
    maximum: int,
    maximum_gap: int,
    protected: set[int],
) -> tuple[list[int], dict[int, str]]:
    """Globally feasible, quality-weighted path; never relax the cap or seed/gap bounds.

    Reconsider all candidates after greedy deletion gets stuck. A DAG edge joins
    two frames only if it respects the gap and skips no required seed. Dynamic
    programming maximizes a deterministic quality score with exactly `maximum`
    vertices. This guarantees a path when the integer constraints are feasible;
    it does not guarantee visual overlap or successful SfM registration.
    """
    count = len(sharpness)
    if maximum < 2 or maximum > count or maximum_gap < 1:
        raise ValueError("invalid keyframe budget or gap")
    minimum = minimum_keyframe_count(count, protected, maximum_gap)
    anchors = sorted(protected | {0, count - 1})
    if minimum > maximum:
        raise ValueError(
            f"infeasible keyframe budget: need at least {minimum} frames with "
            f"protected seeds and maximum gap {maximum_gap}, cap is {maximum}"
        )
    motion = {metric.destination: metric.motion_ratio for metric in transitions}
    motion_scale = max(motion.values(), default=0.0) or 1.0
    clarity_scale = max(sharpness, default=0.0) or 1.0
    priority = {"minimum-coverage": 0, "maximum-gap": 1, "motion": 2,
                "weak-track-bridge-before": 3, "weak-track-bridge-after": 3}
    scores = [
        priority.get(reasons.get(i, "").removesuffix("+local-clarity"), 0)
        + 0.25 * motion.get(i, 0.0) / motion_scale
        + 0.125 * sharpness[i] / clarity_scale
        for i in range(count)
    ]
    anchors_set = set(anchors)
    lower_bounds = []
    last_anchor = 0
    for index in range(count):
        lower_bounds.append(max(last_anchor, index - maximum_gap))
        if index in anchors_set:
            last_anchor = index
    previous = [-math.inf] * count
    previous[0] = scores[0]
    parents = [array("i", [-1]) * count for _ in range(maximum + 1)]
    for size in range(2, maximum + 1):
        current = [-math.inf] * count
        for index in range(size - 1, min(count, (size - 1) * maximum_gap + 1)):
            best = -math.inf
            for predecessor in range(lower_bounds[index], index):
                if previous[predecessor] > best:
                    best = previous[predecessor]
                    parents[size][index] = predecessor
            if best != -math.inf:
                current[index] = best + scores[index]
        previous = current
    if previous[-1] == -math.inf:
        raise ValueError("no feasible keyframe path despite feasible budget")
    path = [count - 1]
    for size in range(maximum, 1, -1):
        path.append(parents[size][path[-1]])
    path.reverse()
    return path, {i: "budget-dp:" + reasons.get(i, "connectivity-reselection") for i in path}


def budgeted_timestamp_path(
    times: Sequence[float], sharpness: Sequence[float],
    transitions: Sequence[TransitionMetric], reasons: dict[int, str], maximum: int,
) -> tuple[list[int], dict[int, str], float]:
    """Keep the experimental video's true-time gap bounded after nonuniform sampling."""
    count = len(times)
    if count != len(sharpness) or maximum < 2 or maximum > count:
        raise ValueError("invalid dynamic-video timestamp budget")
    if any(not math.isfinite(value) or value < 0 for value in times):
        raise ValueError("invalid dynamic-video timestamp")
    if any(first >= second for first, second in pairwise(times)):
        raise ValueError("dynamic-video timestamps must increase strictly")
    if count <= maximum:
        return list(range(count)), {i: reasons.get(i, "all-candidates") for i in range(count)}, max(
            (b - a for a, b in pairwise(times)), default=0.0,
        )

    def minimum_count(gap: float) -> int:
        position, used = 0, 1
        while position < count - 1:
            following = bisect_right(times, times[position] + gap + 1e-8) - 1
            if following <= position:
                return count + 1
            position = following
            used += 1
        return used

    duration = times[-1] - times[0]
    maximum_gap = max(
        max(b - a for a, b in pairwise(times)),
        duration / (maximum - 1) * 1.5,
    )
    while minimum_count(maximum_gap) > maximum:
        maximum_gap = min(duration, maximum_gap * 1.25)
        if maximum_gap >= duration:
            break
    motion = {metric.destination: metric.motion_ratio for metric in transitions}
    motion_scale = max(motion.values(), default=0.0) or 1.0
    clarity_scale = max(sharpness, default=0.0) or 1.0
    priority = {"minimum-coverage": 0, "maximum-gap": 1, "motion": 2,
                "weak-track-bridge-before": 3, "weak-track-bridge-after": 3}
    scores = [
        priority.get(reasons.get(i, "").removesuffix("+local-clarity"), 0)
        + 0.25 * motion.get(i, 0.0) / motion_scale
        + 0.125 * sharpness[i] / clarity_scale
        for i in range(count)
    ]
    lower = [bisect_left(times, value - maximum_gap - 1e-8) for value in times]
    previous = [-math.inf] * count
    previous[0] = scores[0]
    parents = [array("i", [-1]) * count for _ in range(maximum + 1)]
    for size in range(2, maximum + 1):
        current = [-math.inf] * count
        for index in range(size - 1, count):
            best = -math.inf
            for predecessor in range(lower[index], index):
                if previous[predecessor] > best:
                    best = previous[predecessor]
                    parents[size][index] = predecessor
            if best != -math.inf:
                current[index] = best + scores[index]
        previous = current
    if previous[-1] == -math.inf:
        raise ValueError("no feasible main-map path within the source-time budget")
    selected = [count - 1]
    for size in range(maximum, 1, -1):
        selected.append(parents[size][selected[-1]])
    selected.reverse()
    return selected, {i: "time-budget-dp:" + reasons.get(i, "coverage") for i in selected}, maximum_gap


def limit_selected_frames(
    selected: list[int],
    reasons: dict[int, str],
    sharpness: Sequence[float],
    transitions: Sequence[TransitionMetric],
    *,
    maximum: int,
    maximum_gap: int,
    protected: set[int] | None = None,
) -> tuple[list[int], dict[int, str]]:
    """Remove the least useful redundant views without breaking connectivity.

    The adaptive selector can retain many extra views around fast motion or weak
    tracks.  Two-level SfM only needs a bounded main map, so redundant internal
    views are removed in ascending quality order while enforcing the same
    maximum temporal gap as the original selection.  The first and last views
    are never removed.
    """

    if maximum < 2:
        raise ValueError("maximum frame count must be at least two")
    if len(selected) <= maximum:
        return selected, reasons

    kept = selected.copy()
    original_reasons = reasons.copy()
    reasons = reasons.copy()
    protected = protected or set()
    motion_by_destination = {
        metric.destination: metric.motion_ratio for metric in transitions
    }
    reason_priority = {
        "minimum-coverage": 0,
        "maximum-gap": 1,
        "maximum-gap+local-clarity": 1,
        "motion": 2,
        "motion+local-clarity": 2,
        "weak-track-bridge-before": 3,
        "weak-track-bridge-after": 3,
        "first-frame": 4,
        "last-frame": 4,
    }

    while len(kept) > maximum:
        removable: list[tuple[tuple[float, ...], int, int]] = []
        for position in range(1, len(kept) - 1):
            previous = kept[position - 1]
            index = kept[position]
            following = kept[position + 1]
            if index in protected:
                continue
            if following - previous > maximum_gap:
                continue
            reason = reasons.get(index, "")
            priority = reason_priority.get(reason, 2)
            motion = motion_by_destination.get(index, 0.0)
            removable.append(
                (
                    (
                        float(priority),
                        float(motion),
                        float(sharpness[index]),
                        float(index),
                    ),
                    position,
                    index,
                )
            )
        if not removable:
            return budgeted_keyframe_path(
                sharpness, transitions, original_reasons,
                maximum=maximum, maximum_gap=maximum_gap, protected=protected,
            )
        _, position, index = min(removable)
        kept.pop(position)
        reasons.pop(index, None)

    return kept, reasons


def select_keyframe_indices(
    sharpness: Sequence[float],
    transitions: Sequence[TransitionMetric],
    *,
    analysis_fps: float,
    min_output_fps: float,
    target_motion_ratio: float,
    min_track_ratio: float,
    min_inliers: int,
    min_frames: int,
    blur_preference_ratio: float,
    maximum_gap: int | None = None,
) -> tuple[list[int], dict[int, str]]:
    if not sharpness:
        return [], {}
    if len(transitions) != len(sharpness) - 1:
        raise ValueError("one transition metric is required for each adjacent frame pair")
    if maximum_gap is None:
        if analysis_fps <= 0 or min_output_fps <= 0 or min_output_fps > analysis_fps:
            raise ValueError("frame-rate bounds are invalid")
        max_gap = max(1, math.ceil(analysis_fps / min_output_fps))
    else:
        if maximum_gap < 1:
            raise ValueError("maximum keyframe gap must be positive")
        max_gap = maximum_gap
    selected = {0}
    reasons = {0: "first-frame"}
    last_selected = 0
    accumulated_motion = 0.0

    for destination, metric in enumerate(transitions, start=1):
        if metric.destination != destination:
            raise ValueError("transition metrics must be in chronological order")
        accumulated_motion += metric.motion_ratio
        gap = destination - last_selected
        connection_weak = metric.inlier_points < min_inliers or metric.track_ratio < min_track_ratio

        if connection_weak:
            bridge = destination - 1
            if bridge > last_selected:
                selected.add(bridge)
                reasons[bridge] = "weak-track-bridge-before"
            selected.add(destination)
            reasons[destination] = "weak-track-bridge-after"
            last_selected = destination
            accumulated_motion = 0.0
            continue

        reached_motion = accumulated_motion >= target_motion_ratio
        reached_gap = gap >= max_gap
        if not reached_motion and not reached_gap:
            continue

        choice = destination
        reason = "motion" if reached_motion else "maximum-gap"
        previous = destination - 1
        if (
            not reached_gap
            and previous > last_selected
            and sharpness[destination] < sharpness[previous] * blur_preference_ratio
        ):
            choice = previous
            reason += "+local-clarity"

        selected.add(choice)
        reasons[choice] = reason
        last_selected = choice
        accumulated_motion = metric.motion_ratio if choice == previous else 0.0

    last = len(sharpness) - 1
    selected.add(last)
    reasons.setdefault(last, "last-frame")
    ensure_minimum_coverage(selected, reasons, sharpness, min_frames)
    return sorted(selected), reasons


def load_analysis_image(cv2: Any, path: Path, long_edge: int) -> Any:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"could not decode candidate frame: {path}")
    height, width = image.shape[:2]
    scale = min(1.0, long_edge / max(height, width))
    if scale < 1.0:
        image = cv2.resize(
            image,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def frame_sharpness(cv2: Any, gray: Any) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def transition_metric(
    cv2: Any,
    np: Any,
    previous: Any,
    current: Any,
    index: int,
) -> TransitionMetric:
    points = cv2.goodFeaturesToTrack(
        previous,
        maxCorners=800,
        qualityLevel=0.01,
        minDistance=7,
        blockSize=7,
    )
    if points is None or len(points) < 8:
        return TransitionMetric(index, 0.0, 0.0, 0, 0)

    forward, forward_status, _ = cv2.calcOpticalFlowPyrLK(
        previous,
        current,
        points,
        None,
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if forward is None or forward_status is None:
        return TransitionMetric(index, 0.0, 0.0, len(points), 0)
    backward, backward_status, _ = cv2.calcOpticalFlowPyrLK(
        current,
        previous,
        forward,
        None,
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if backward is None or backward_status is None:
        return TransitionMetric(index, 0.0, 0.0, len(points), 0)

    origin = points.reshape(-1, 2)
    destination = forward.reshape(-1, 2)
    returned = backward.reshape(-1, 2)
    valid = (
        forward_status.reshape(-1).astype(bool)
        & backward_status.reshape(-1).astype(bool)
        & (np.linalg.norm(returned - origin, axis=1) <= 1.5)
    )
    origin = origin[valid]
    destination = destination[valid]
    if len(origin) < 8:
        return TransitionMetric(index, 0.0, 0.0, len(points), 0)

    _, inlier_mask = cv2.estimateAffinePartial2D(
        origin,
        destination,
        method=cv2.RANSAC,
        ransacReprojThreshold=2.5,
        maxIters=1000,
        confidence=0.99,
        refineIters=10,
    )
    if inlier_mask is None:
        inliers = np.ones(len(origin), dtype=bool)
    else:
        inliers = inlier_mask.reshape(-1).astype(bool)
    inlier_count = int(inliers.sum())
    if inlier_count == 0:
        return TransitionMetric(index, 0.0, 0.0, len(points), 0)

    displacement = np.linalg.norm(destination[inliers] - origin[inliers], axis=1)
    diagonal = math.hypot(previous.shape[1], previous.shape[0])
    motion_ratio = float(np.median(displacement) / max(diagonal, 1.0))
    return TransitionMetric(
        destination=index,
        motion_ratio=motion_ratio,
        track_ratio=inlier_count / len(points),
        tracked_points=len(points),
        inlier_points=inlier_count,
    )


def materialize(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--metrics-csv", type=Path, required=True)
    parser.add_argument("--analysis-fps", type=float, default=16.0)
    parser.add_argument("--min-output-fps", type=float, default=4.0)
    parser.add_argument("--target-motion-ratio", type=float, default=0.012)
    parser.add_argument("--min-track-ratio", type=float, default=0.35)
    parser.add_argument("--min-inliers", type=int, default=40)
    parser.add_argument("--min-frames", type=int, default=10)
    parser.add_argument(
        "--max-frames",
        type=int,
        help=(
            "Bound a two-level SfM main map while preserving the configured "
            "maximum temporal gap"
        ),
    )
    parser.add_argument("--analysis-long-edge", type=int, default=448)
    parser.add_argument("--blur-preference-ratio", type=float, default=0.72)
    parser.add_argument("--cleanup-input", action="store_true")
    parser.add_argument(
        "--order-manifest",
        type=Path,
        help=(
            "Optional JSON manifest whose database_image_order array defines "
            "the chronological candidate order"
        ),
    )
    parser.add_argument(
        "--required-manifest",
        type=Path,
        help=(
            "Optional scene-frame manifest whose worldmirror_frames must be "
            "retained in the bounded main map"
        ),
    )
    return parser


def ordered_candidates(input_dir: Path, order_manifest: Path | None) -> list[Path]:
    available = {
        path.name: path
        for path in input_dir.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    }
    if order_manifest is None:
        return [available[name] for name in sorted(available)]

    payload = json.loads(order_manifest.read_text(encoding="utf-8"))
    ordered_names = [str(name) for name in payload["database_image_order"]]
    if len(ordered_names) != len(set(ordered_names)):
        raise ValueError("order manifest contains duplicate image names")
    missing = [name for name in ordered_names if name not in available]
    extra = sorted(set(available) - set(ordered_names))
    if missing or extra:
        raise ValueError(
            "order manifest does not match candidate images: "
            f"missing={missing[:5]}, extra={extra[:5]}"
        )
    return [available[name] for name in ordered_names]


def required_candidate_indices(
    candidates: Sequence[Path], required_manifest: Path | None
) -> set[int]:
    if required_manifest is None:
        return set()
    payload = json.loads(required_manifest.read_text(encoding="utf-8"))
    required_names = {
        str(entry["name"]) for entry in payload.get("worldmirror_frames", [])
    }
    positions = {path.name: index for index, path in enumerate(candidates)}
    missing = sorted(required_names - positions.keys())
    if missing:
        raise ValueError(
            f"required manifest references missing candidate images: {missing[:5]}"
        )
    return {positions[name] for name in required_names}


def input_kind_from_manifests(*paths: Path | None) -> str:
    """Legacy/missing metadata stays video; only explicit photos use photo policy."""
    kinds = set()
    for path in paths:
        if path is None:
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("scene manifest must be an object")
        kind = payload.get("input_kind")
        if kind is None:
            continue
        if kind not in ("video", "images"):
            raise ValueError(f"unsupported scene input kind: {kind}")
        kinds.add(kind)
    if len(kinds) > 1:
        raise ValueError("scene manifests disagree about input kind")
    return next(iter(kinds), "video")


def main() -> None:
    args = build_parser().parse_args()
    input_dir = args.input_dir.resolve()
    output_dir = args.output_dir.resolve()
    if not input_dir.is_dir():
        raise SystemExit(f"candidate frame directory is missing: {input_dir}")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise SystemExit(f"output directory is not empty: {output_dir}")
    if args.analysis_long_edge < 64 or args.min_inliers < 4 or args.min_frames < 2:
        raise SystemExit("selector limits are invalid")
    if args.max_frames is not None and args.max_frames < args.min_frames:
        raise SystemExit("max-frames must be greater than or equal to min-frames")
    if not 0 < args.target_motion_ratio < 1:
        raise SystemExit("target-motion-ratio must be between 0 and 1")
    if not 0 <= args.min_track_ratio <= 1 or not 0 < args.blur_preference_ratio <= 1:
        raise SystemExit("selector ratios are invalid")

    try:
        candidates = ordered_candidates(input_dir, args.order_manifest)
        required = required_candidate_indices(candidates, args.required_manifest)
        input_kind = input_kind_from_manifests(args.order_manifest, args.required_manifest)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, OSError) as exc:
        raise SystemExit(f"invalid keyframe ordering manifest: {exc}") from exc
    if len(candidates) < 2:
        raise SystemExit(f"too few candidate frames: {len(candidates)}")

    try:
        maximum_gap, minimum_required = plan_keyframe_gap(
            len(candidates), protected=required, input_kind=input_kind,
            maximum=args.max_frames, analysis_fps=args.analysis_fps,
            min_output_fps=args.min_output_fps,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise SystemExit("OpenCV and NumPy are required for adaptive keyframe selection") from exc

    sharpness: list[float] = []
    transitions: list[TransitionMetric] = []
    previous = None
    for index, path in enumerate(candidates):
        current = load_analysis_image(cv2, path, args.analysis_long_edge)
        sharpness.append(frame_sharpness(cv2, current))
        if previous is not None:
            transitions.append(transition_metric(cv2, np, previous, current, index))
        previous = current

    selected, reasons = select_keyframe_indices(
        sharpness,
        transitions,
        analysis_fps=args.analysis_fps,
        min_output_fps=args.min_output_fps,
        target_motion_ratio=args.target_motion_ratio,
        min_track_ratio=args.min_track_ratio,
        min_inliers=args.min_inliers,
        min_frames=args.min_frames,
        blur_preference_ratio=args.blur_preference_ratio,
        maximum_gap=maximum_gap if input_kind == "images" else None,
    )
    for index in required:
        if index not in reasons:
            selected.append(index)
        reasons[index] = "required-worldmirror-seed"
    selected = sorted(set(selected))
    if args.max_frames is not None:
        try:
            selected, reasons = limit_selected_frames(
                selected,
                reasons,
                sharpness,
                transitions,
                maximum=args.max_frames,
                maximum_gap=maximum_gap,
                protected=required,
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    source_time_gap = None
    if args.order_manifest is not None:
        order_payload = json.loads(args.order_manifest.read_text(encoding="utf-8"))
        source_times = order_payload.get("source_timestamps_seconds")
        if source_times is not None:
            if required or set(source_times) != {path.name for path in candidates}:
                raise SystemExit("dynamic video timeline does not match main-map candidates")
            try:
                selected, reasons, source_time_gap = budgeted_timestamp_path(
                    [float(source_times[path.name]) for path in candidates],
                    sharpness, transitions, reasons,
                    args.max_frames or len(candidates),
                )
            except (TypeError, ValueError) as exc:
                raise SystemExit(f"invalid dynamic video timeline: {exc}") from exc
    output_dir.mkdir(parents=True, exist_ok=True)
    for index in selected:
        materialize(candidates[index], output_dir / candidates[index].name)

    incoming = {metric.destination: metric for metric in transitions}
    args.metrics_csv.parent.mkdir(parents=True, exist_ok=True)
    with args.metrics_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "index",
                "filename",
                "selected",
                "reason",
                "sharpness",
                "incoming_motion_ratio",
                "incoming_track_ratio",
                "incoming_tracked_points",
                "incoming_inlier_points",
            ),
        )
        writer.writeheader()
        for index, path in enumerate(candidates):
            metric = incoming.get(index)
            writer.writerow(
                {
                    "index": index,
                    "filename": path.name,
                    "selected": int(index in reasons),
                    "reason": reasons.get(index, ""),
                    "sharpness": f"{sharpness[index]:.6f}",
                    "incoming_motion_ratio": (
                        f"{metric.motion_ratio:.8f}" if metric is not None else ""
                    ),
                    "incoming_track_ratio": (
                        f"{metric.track_ratio:.8f}" if metric is not None else ""
                    ),
                    "incoming_tracked_points": metric.tracked_points if metric else "",
                    "incoming_inlier_points": metric.inlier_points if metric else "",
                }
            )

    motion_values = [metric.motion_ratio for metric in transitions]
    duration = (len(candidates) - 1) / args.analysis_fps if input_kind == "video" else None
    manifest = {
        "schema_version": 1,
        "algorithm": IMAGE_ALGORITHM_VERSION if input_kind == "images" else ALGORITHM_VERSION,
        "input_kind": input_kind,
        "candidate_frames": len(candidates),
        "selected_frames": len(selected),
        "analysis_fps": args.analysis_fps if input_kind == "video" else None,
        "effective_selected_fps": (
            max(len(selected) - 1, 0) / duration if duration is not None and duration > 0 else None
        ),
        "min_output_fps": args.min_output_fps if input_kind == "video" else None,
        "maximum_candidate_gap": maximum_gap,
        "maximum_source_time_gap_seconds": source_time_gap,
        "gap_policy": "image-budget-feasible" if input_kind == "images" else "video-temporal-floor",
        "minimum_required_keyframes": minimum_required,
        "max_frames": args.max_frames,
        "cap_selection_method": (
            "time-budget-dp" if source_time_gap is not None else
            "global-budget-dp" if any(r.startswith("budget-dp:") for r in reasons.values())
            else "original-adaptive-greedy"
        ),
        "target_motion_ratio": args.target_motion_ratio,
        "min_track_ratio": args.min_track_ratio,
        "min_inliers": args.min_inliers,
        "analysis_long_edge": args.analysis_long_edge,
        "motion_ratio_median": median(motion_values) if motion_values else 0.0,
        "motion_ratio_p90": quantile(motion_values, 0.9),
        "selected_indices": selected,
        "selected_files": [candidates[index].name for index in selected],
        "selection_reasons": {candidates[index].name: reasons[index] for index in selected},
        "required_files": [candidates[index].name for index in sorted(required)],
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    if args.cleanup_input:
        for path in candidates:
            path.unlink()
        try:
            input_dir.rmdir()
        except OSError:
            pass

    if input_kind == "images":
        print(
            f"Adaptive image SfM keyframes: {len(selected)}/{len(candidates)} "
            f"(no source FPS, budget-feasible max index gap {maximum_gap}, "
            f"{len(required)} protected seeds); only main-map views selected"
        )
    else:
        print(
            f"Adaptive SfM keyframes: {len(selected)}/{len(candidates)} "
            f"({manifest['effective_selected_fps']:.2f} effective FPS, "
            f"max gap {manifest['maximum_candidate_gap']} candidates)"
        )


if __name__ == "__main__":
    main()
