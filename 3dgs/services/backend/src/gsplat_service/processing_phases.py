"""Measured phase boundaries partition the same wait-subtracted work union."""

import json
import math
from collections import defaultdict
from datetime import timezone
from importlib.resources import files

PHASE_GROUPS = {
    "preparing": "preparing",
    "source_download": "preparing",
    "frame_selection": "frames",
    "worldmirror": "worldmirror",
    "alignment": "alignment",
    "feature_extraction": "sfm",
    "feature_matching": "sfm",
    "main_frame_selection": "sfm",
    "main_feature_matching": "sfm",
    "main_match_rescue": "sfm",
    "main_mapping_ba": "sfm",
    "image_retrieval": "sfm",
    "neural_feature_matching": "sfm",
    "geometry_verification": "sfm",
    "mapping_ba": "sfm",
    "sfm": "sfm",
    "sfm_cache": "sfm",
    "undistortion": "validation",
    "validation": "validation",
    "training": "training",
    "preview_export": "exporting",
    "sog_conversion": "exporting",
    "artifact_upload": "exporting",
    "finalizing": "finalizing",
}
# Keep the display contract of already installed cloud clients.
_DISPLAY = json.loads(
    files(__package__).joinpath("public_phase_labels.zh-CN.json").read_text(encoding="utf-8")
)
PHASES = {
    phase: (_DISPLAY["phases"][phase], group)
    for phase, group in PHASE_GROUPS.items()
}

STAGE_PHASE = {
    "probing_video": "preparing",
    "extracting_frames": "frame_selection",
    "colmap": "sfm",
    "validating": "validation",
    "exporting": "preview_export",
    "reconstructing": "worldmirror",
    "aligning": "alignment",
}


def phase_for_stage(stage):
    return STAGE_PHASE.get(stage, stage if stage in PHASES else None)


def stage_label(status, stage, current_phase=None):
    status_labels = _DISPLAY["statuses"]
    if status in status_labels:
        return status_labels[status]
    if current_phase is not None and status == "running":
        return current_phase.label
    phase = phase_for_stage(stage)
    return PHASES[phase][0] if phase else _DISPLAY["fallback"]


def _value(event, name, default=None):
    return event.get(name, default) if isinstance(event, dict) else getattr(event, name, default)


def _time(value):
    if hasattr(value, "timestamp"):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()
    return float(value)


def phase_boundaries(events, overrides=()):
    """The same phase timeline is used for live display and elapsed time."""
    boundaries = []
    phase, bucket = "preparing", "preparing"
    dated = []
    for event in events:
        try:
            when = _time(_value(event, "created_at"))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(when):
            dated.append((when, _value(event, "sequence", 0) or 0, event))
    for when, _, event in sorted(dated, key=lambda item: item[:2]):
        if _value(event, "kind") == "timing":
            name = _value(event, "message")
            if name not in PHASES:
                continue
        else:
            stage, message = _value(event, "stage"), str(_value(event, "message", ""))
            name = phase_for_stage(stage)
            if name is None:
                continue
            if stage == "exporting":
                # Older event rows contain localized text instead of phase IDs.
                normalized = message.casefold()
                if any(word in normalized for word in ("upload", "callback", "\u4e0a\u4f20", "\u56de\u8c03", "\u8865\u4f20")):
                    name = "artifact_upload"
                elif "sog" in normalized and any(
                    word in normalized for word in ("compress", "convert", "\u538b\u7f29", "\u8f6c\u6362")
                ):
                    name = "sog_conversion"
            # Repeated progress in a coarse stage cannot erase its fine phase.
            if PHASES[name][1] == bucket and name in {
                "preparing",
                "frame_selection",
                "sfm",
                "validation",
                "training",
                "preview_export",
            }:
                continue
        phase, bucket = name, PHASES[name][1]
        boundaries.append((when, phase))
    if overrides:
        # Recorded native spans override coarse CLI events ONLY inside their
        # actual start/end. On exit, restore the real coarse phase at that time.
        spans = []
        for row in overrides:
            try:
                start, finish, name = float(row["started"]), float(row["finished"]), row["phase"]
                if name in PHASES and math.isfinite(start) and math.isfinite(finish) and finish >= start:
                    spans.append((start, finish, name))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        points = sorted({when for when, _ in boundaries} | {x for a, b, _ in spans for x in (a, b)})
        merged = []
        for when in points:
            base = "preparing"
            for date, name in boundaries:
                if date > when:
                    break
                base = name
            current = [(a, b, name) for a, b, name in spans if a <= when < b]
            selected = max(current, key=lambda r: r[0])[2] if current else base
            if not merged or merged[-1][1] != selected:
                merged.append((when, selected))
        boundaries = merged
    return boundaries


def phase_breakdown(intervals, events, overrides=(), *, boundaries=None):
    """No estimated inner stages: old jobs retain explicitly labelled groups."""
    active = []
    for start, finish in sorted(intervals):
        if active and start <= active[-1][1]:
            active[-1] = (active[-1][0], max(finish, active[-1][1]))
        else:
            active.append((start, finish))
    if not active:
        return []
    if boundaries is None:
        boundaries = phase_boundaries(events, overrides)
    totals = defaultdict(float)
    order = []
    phase, previous = "preparing", active[0][0]
    for when, next_phase in [*boundaries, (active[-1][1], "finalizing")]:
        if when <= previous:
            phase = next_phase
            continue
        seconds = sum(max(0.0, min(when, b) - max(previous, a)) for a, b in active)
        if seconds:
            if phase not in totals:
                order.append(phase)
            totals[phase] += seconds
        previous, phase = when, next_phase
        if previous >= active[-1][1]:
            break
    return [
        {"stage": name, "label": PHASES[name][0], "processing_seconds": totals[name]}
        for name in order
    ]
