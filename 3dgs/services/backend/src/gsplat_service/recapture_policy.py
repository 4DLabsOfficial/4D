"""Versioned algorithm-API decisions, following OOOSplat Reshoot v2.

Reference: ooolabdev/ooosplat@82d46203635dfb338f8fa5118c9c09bd66f905ec,
docs/RESHOOT_V2.md and src-tauri/src/pipeline/reshoot.rs. This module does
not alter ordinary generation, frame selection, training presets, or Apps.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

UPSTREAM_REVISION = "82d46203635dfb338f8fa5118c9c09bd66f905ec"
RECAPTURE_API_VERSION = 1


class ModelCondition(str, Enum):
    GOOD = "good"
    APPEARANCE = "appearance"
    GEOMETRY = "geometry"
    UNSURE = "unsure"


class CameraRelation(str, Enum):
    SAME = "same"
    DIFFERENT = "different"
    UNSURE = "unsure"


@dataclass(frozen=True)
class RecapturePlan:
    reconstruction: str
    training: str
    old_and_new_images_jointly_trained: bool = True
    original_project_read_only: bool = True
    normal_training_recipe: bool = True
    minimum_new_registered_images: int = 1


def resolve_plan(
    condition: ModelCondition,
    *,
    incremental_available: bool,
    trusted_unedited_ply_available: bool,
) -> RecapturePlan:
    """Match upstream's initial decision, not an automatic fallback policy.

    Missing or invalid base assets must fail source validation BEFORE calling
    this function; unavailable incremental capability is not an OOM signal.
    """
    reconstruction = (
        "full"
        if condition == ModelCondition.GEOMETRY or not incremental_available
        else "incremental"
    )
    training = (
        "warm"
        if reconstruction == "incremental"
        and trusted_unedited_ply_available
        and condition == ModelCondition.GOOD
        else "cold"
    )
    return RecapturePlan(reconstruction=reconstruction, training=training)


def may_reuse_camera(
    relation: CameraRelation,
    *,
    source_camera_count: int,
    working_pixels_and_orientation_match: bool,
) -> bool:
    """Same dimensions/device alone are not proof of shared intrinsics."""
    return (
        relation == CameraRelation.SAME
        and source_camera_count == 1
        and working_pixels_and_orientation_match
    )


def permitted_fallback(
    *,
    allow_fallback: bool,
    reason: str,
    already_attempted: bool,
) -> str | None:
    """Only explicit algorithm failures may trigger one authorized retry.

    OOM/device loss/network/disk/process errors and cancellation are NOT
    algorithm failures, even when allow_fallback is true.
    """
    if not allow_fallback or already_attempted:
        return None
    return {
        "no_new_registrations": "full_reconstruction",
        "coordinate_mismatch": "full_reconstruction",
        "invalid_warm_result": "cold_training",
    }.get(reason)
