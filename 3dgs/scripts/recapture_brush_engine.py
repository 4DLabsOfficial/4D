#!/usr/bin/env python3
"""Recapture training with main's existing paired image/camera undistortion.

SfM and Reshoot v2 decisions are unchanged. Keep a warm init byte-identical
when the paired dataset path changes, and never leave a stale init on cold
fallback. Ordinary generation continues using ooosplat_engine directly.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

import ooosplat_engine
from ooosplat_multicamera import (
    PHOTO_PROFILE_VARIABLE,
    PROFILE,
    PROFILE_VARIABLE,
    VIDEO_PROFILE_VARIABLE,
    prepare_brush_arguments,
)


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def paired_arguments(
    args: list[str], environment: dict[str, str], *, prepare=prepare_brush_arguments
) -> list[str]:
    raw = ooosplat_engine.brush_dataset(args)
    positions = [
        i
        for i, arg in enumerate(args)
        if Path(arg).is_absolute() and Path(arg).resolve() == raw
    ]
    if len(positions) != 1:
        raise ValueError("ambiguous native Brush dataset position")
    index = positions[0]
    # The established main adapter expects the positional directory last.
    # Restore the original ordering afterwards, preserving all native values.
    normalized = args[:index] + args[index + 1 :] + [str(raw)]
    paired_env = environment.copy()
    paired_env[PROFILE_VARIABLE] = PROFILE
    prepared = prepare(normalized, paired_env)
    target = Path(prepared[-1]).resolve(strict=True)
    if target == raw:
        raise ValueError(
            "paired geometry preparation did not produce an independent dataset"
        )
    initial, paired_initial = raw / "init.ply", target / "init.ply"
    before = digest(initial) if initial.is_file() else None
    existing = digest(paired_initial) if paired_initial.is_file() else None
    if existing is not None and existing != before:
        # Preserve diagnostic data, while preventing a stale warm start after
        # the native core explicitly chose cold training.
        # Brush loads ANY .ply as a fallback initializer, not just init.ply.
        # Keep diagnostics with a non-PLY extension so cold really stays cold.
        paired_initial.rename(
            target / ("init.before-" + uuid.uuid4().hex + ".previous")
        )
    if before is not None and not paired_initial.exists():
        pending = target / (".init." + uuid.uuid4().hex + ".partial")
        with initial.open("rb") as source, pending.open("xb") as destination:
            shutil.copyfileobj(source, destination, 4 * 1024 * 1024)
        if digest(pending) != before:
            raise ValueError("warm initializer changed while preparing paired geometry")
        pending.replace(paired_initial)
    after = digest(paired_initial) if paired_initial.is_file() else None
    if before != after:
        raise ValueError(
            "paired dataset does not preserve native warm/cold initialization"
        )
    receipt = {
        "raw_dataset": str(raw),
        "paired_dataset": str(target),
        "source_init_sha256": before,
        "paired_init_sha256": after,
        "native_training_parameters_unchanged": True,
        "original_images_and_raw_cameras_retained": True,
    }
    (
        target / ("splatcapture-recapture-paired-" + uuid.uuid4().hex + ".json")
    ).write_text(json.dumps(receipt, indent=2) + "\n")
    result = args.copy()
    result[index] = str(target)
    return result


def main() -> None:
    sys.argv[0] = "brush_app"
    if any(arg in {"--help", "-h", "--version"} for arg in sys.argv[1:]):
        sys.argv[1:] = ["--help" if arg == "-h" else arg for arg in sys.argv[1:]]
        ooosplat_engine.main()
        return
    sys.argv[1:] = paired_arguments(sys.argv[1:], dict(os.environ))
    # Preparation above already applied the paired warp. Do not apply it again
    # through the ordinary engine's own optional preprocessing hook.
    for variable in (PROFILE_VARIABLE, PHOTO_PROFILE_VARIABLE, VIDEO_PROFILE_VARIABLE):
        os.environ.pop(variable, None)
    ooosplat_engine.main()


if __name__ == "__main__":
    main()
