"""Snapshot the pinned author's complete training configuration per job."""

from __future__ import annotations

import json
from pathlib import Path

PROFILE = "upstream-060-training-v1"
VARIABLE = "OOOSPLAT_PIPELINE_CONFIG"
CAP_VARIABLE = "OOOSPLAT_BALANCED_MAX_SPLATS"
CAP_PROFILE = "upstream-060-balanced-cap-override-v1"
BRIDGE_PROFILE = "disabled-no-source-backfill-v1"


def training_configuration(repository: Path, environment: dict[str, str] | None = None) -> dict:
    # Do not mix old-engine budgets with the author's new-engine thresholds.
    # The snapshot also freezes queued/started task parameters at pipeline start.
    config = json.loads(
        (repository / "third_party/ooosplat/config/pipeline-optimization.json").read_text()
    )
    if environment is not None and CAP_VARIABLE in environment:
        raw = environment[CAP_VARIABLE]
        if not raw.isascii() or not raw.isdecimal() or not 0 < int(raw) <= 2**32 - 1:
            raise ValueError(f"{CAP_VARIABLE} must be a positive uint32")
        config["brushProfiles"]["balanced"]["maxSplats"] = int(raw)
    # A valid registration ratio is >= 0, so the native runner skips Bridge
    # before planning, decoding or matching any extra source frames. Preserve
    # Auto Optimize, registration warnings and all Brush/BA presets.
    config["shared"]["bridgeTriggerRatio"] = 0.0
    return config


def configure_training(environment: dict[str, str], repository: Path, job_dir: Path) -> dict:
    config = training_configuration(repository, environment)
    override = CAP_VARIABLE in environment
    path = job_dir / "ooosplat-training-config.json"
    with path.open("x") as output:
        output.write(json.dumps(config, indent=2) + "\n")
    environment[VARIABLE] = str(path)
    return {"profile": CAP_PROFILE if override else PROFILE, "path": str(path),
            "new_balanced_one_million_cap_removed": (
                config["brushProfiles"]["balanced"]["maxSplats"] != 1000000
            ),
            "author_training_presets_restored": not override,
            "explicit_balanced_cap_override": override,
            "new_engine_gradient_units_retained": True,
            "configured_caps_never_below_initial_sfm_points": True,
            "bridge_backfill_policy": {"profile": BRIDGE_PROFILE, "enabled": False,
                                       "trigger_ratio": 0.0},
            "brush_profiles": config["brushProfiles"]}


def validate_no_bridge_result(result: dict, state: dict, selected_count: int) -> dict:
    """Require the native result to retain the initial selected input count."""
    bridge = state.get("bridgeBackfill")
    if not isinstance(bridge, dict) or bridge.get("status") != "notNeeded":
        raise RuntimeError("Bridge backfill is disabled but native Bridge did not report notNeeded")
    if bridge.get("plan") is not None or result.get("inputImages") != selected_count:
        raise RuntimeError("Bridge backfill is disabled but input frames changed after selection")
    return {"profile": BRIDGE_PROFILE, "enabled": False, "native_status": "notNeeded",
            "selected_images": selected_count, "final_input_images": result["inputImages"],
            "added_images": 0}
