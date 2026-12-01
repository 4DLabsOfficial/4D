"""Explicit video-only experiment switches; photo handling stays unchanged."""

from __future__ import annotations

MODE_VARIABLE = "OOOSPLAT_VIDEO_PREPROCESS"
CLARITY_VARIABLE = "OOOSPLAT_VIDEO_CLARITY_PROFILE"
GEOMETRY_VARIABLE = "OOOSPLAT_VIDEO_GEOMETRY_PROFILE"
CLARITY_PROFILE = "local-clarity-window-v1"
GEOMETRY_PROFILE = "video-pinhole-v1"
MODES = {"off", "clarity", "undistort", "both"}


def configuration(mode: str) -> dict:
    if mode not in MODES:
        raise ValueError(f"unknown video preprocessing mode: {mode}")
    return {
        "mode": mode,
        "clarity_profile": CLARITY_PROFILE if mode in {"clarity", "both"} else None,
        "geometry_profile": GEOMETRY_PROFILE if mode in {"undistort", "both"} else None,
        "window_radius_source_frames": 2 if mode in {"clarity", "both"} else None,
        "change_frame_budget": False,
        "worldmirror_used": False,
    }


def configure_environment(environment: dict[str, str], *, video: bool, script: str) -> dict:
    settings = configuration(environment.get(MODE_VARIABLE, "both") if video else "off")
    for name in (CLARITY_VARIABLE, GEOMETRY_VARIABLE,
                 "OOOSPLAT_VIDEO_CLARITY_SCRIPT", "OOOSPLAT_VIDEO_CLARITY_PYTHON"):
        environment.pop(name, None)
    if settings["clarity_profile"]:
        environment[CLARITY_VARIABLE] = settings["clarity_profile"]
        environment["OOOSPLAT_VIDEO_CLARITY_SCRIPT"] = script
        # Existing CPU OpenCV installation; never import WorldMirror or CUDA here.
        environment["OOOSPLAT_VIDEO_CLARITY_PYTHON"] = environment.get(
            "OOOSPLAT_VIDEO_ANALYSIS_PYTHON", "/data/axzt/conda_envs/gsplat-ppisp/bin/python"
        )
    if settings["geometry_profile"]:
        environment[GEOMETRY_VARIABLE] = settings["geometry_profile"]
    return settings
