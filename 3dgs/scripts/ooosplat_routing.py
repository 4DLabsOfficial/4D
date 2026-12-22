"""Keep upstream small-job SfM options; opt into improvements only above the main-map budget.

Routing counts the actual prepared frames/database, not ZIP members, original
video frames or a guessed duration. CUDA isolation and requested GPU BA remain
available on both routes. An absent selector leaves in-flight jobs unchanged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ooosplat_matching import MAIN_MAP_IMAGES, MATCHERS, option_value, prepared_image_count

PROFILE_VARIABLE = "OOOSPLAT_PROCESSING_PROFILE"
PROFILE = "upstream-small-improved-large-v1"
THRESHOLD = MAIN_MAP_IMAGES
POLICY_FILE = "splatcapture-processing.json"
CONDITIONAL_PROFILES = (
    "OOOSPLAT_SFM_PROFILE",
    "OOOSPLAT_MATCHING_PROFILE",
    "OOOSPLAT_LARGE_DATASET_PROFILE",
)


def configuration(environment: dict[str, str]) -> dict | None:
    profile = environment.get(PROFILE_VARIABLE)
    if profile is None:
        return None
    if profile != PROFILE:
        raise ValueError("unknown OOOSplat processing profile")
    if environment.get("OOOSPLAT_COLMAP_BACKEND") not in {"native-success42", "ooosplat-060"}:
        raise ValueError("processing routes require pinned COLMAP 4.2")
    if int(environment.get("OOOSPLAT_EXHAUSTIVE_MAX_IMAGES", str(THRESHOLD))) != THRESHOLD:
        raise ValueError(f"upstream-small routing requires a consistent {THRESHOLD}-image threshold")
    main_map_max_images = int(environment.get("OOOSPLAT_MAIN_MAP_IMAGES", str(THRESHOLD)))
    if main_map_max_images < 20:
        raise ValueError("main-map budget must be at least 20")
    return {
        "profile": PROFILE,
        "threshold": THRESHOLD,
        "main_map_max_images": main_map_max_images,
        "count_basis": "actual prepared frame files, then read-only COLMAP database",
        "small_route": "upstream SfM options, no extra seed/threads/loop overrides",
        "large_route": (
            f"upstream incremental SfM up to {main_map_max_images} images; above that, "
            "bounded main map then all-image registration/triangulation/BA"
        ),
        "gpu_adapters_on_both_routes": (
            "COLMAP 4.2.1 CUDA isolation and upstream 0.6 BA selection"
            if environment.get("OOOSPLAT_COLMAP_BACKEND") == "ooosplat-060"
            else "COLMAP 4.2 CUDA isolation and requested Ceres GPU BA"
        ),
        "upstream_camera_and_brush_presets_unchanged": True,
    }


def colmap_environment(
    args: list[str], environment: dict[str, str]
) -> tuple[dict[str, str], dict | None]:
    selected = environment.copy()
    if not args or any(a in {"-h", "--help", "--version"} for a in args):
        return selected, None
    config = configuration(environment)
    if config is None or args[0] not in MATCHERS | {
        "feature_extractor",
        "matches_importer",
        "mapper",
    }:
        return selected, None
    database = Path(option_value(args, "--database_path"))
    if args[0] == "feature_extractor":
        frames = Path(option_value(args, "--image_path")).resolve(strict=True)
        if not frames.is_dir():
            raise ValueError("prepared image path must be a directory")
        count = sum(
            p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"} for p in frames.iterdir()
        )
        if count == 0:
            raise ValueError("no prepared frames for processing route")
        basis = "prepared_frame_files"
    else:
        count = prepared_image_count(database)
        basis = "read_only_colmap_database"
    small = count <= THRESHOLD
    if small:
        for variable in CONDITIONAL_PROFILES:
            selected.pop(variable, None)
    audit = {
        "profile": PROFILE,
        "threshold": THRESHOLD,
        "route": "upstream-small" if small else "improved-large",
        "prepared_images": count,
        "count_basis": basis,
        "database_path": str(database.resolve()),
        "command": args[0],
        "upstream_arguments": args.copy(),
        "conditional_profiles_enabled": {
            variable: selected.get(variable) for variable in CONDITIONAL_PROFILES
        },
        "gpu_ba_profile": selected.get("OOOSPLAT_BA_PROFILE"),
    }
    return selected, audit


def record(audit: dict) -> None:
    """Record actual options, separate from the parent's potential profiles."""
    path = Path(audit["database_path"]).parent / POLICY_FILE
    previous = (
        json.loads(path.read_text())
        if path.exists()
        else {"profile": PROFILE, "threshold": THRESHOLD, "commands": []}
    )
    if previous.get("profile") != PROFILE or previous.get("threshold") != THRESHOLD:
        raise ValueError("processing policy does not belong to this profile")
    previous["commands"].append(audit)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(previous, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)
