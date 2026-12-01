from __future__ import annotations

import pytest

from gsplat_service.recapture_policy import (
    CameraRelation,
    ModelCondition,
    may_reuse_camera,
    permitted_fallback,
    resolve_plan,
)


@pytest.mark.parametrize(
    "condition,reconstruction,training",
    [
        (ModelCondition.GOOD, "incremental", "warm"),
        (ModelCondition.APPEARANCE, "incremental", "cold"),
        (ModelCondition.GEOMETRY, "full", "cold"),
        (ModelCondition.UNSURE, "incremental", "cold"),
    ],
)
def test_initial_decision_matches_upstream(condition, reconstruction, training):
    plan = resolve_plan(condition, incremental_available=True, trusted_unedited_ply_available=True)
    assert (plan.reconstruction, plan.training) == (reconstruction, training)
    assert plan.original_project_read_only and plan.normal_training_recipe
    assert plan.old_and_new_images_jointly_trained
    assert plan.minimum_new_registered_images == 1


def test_untrusted_or_missing_ply_cannot_be_a_warm_initialization():
    plan = resolve_plan(
        ModelCondition.GOOD, incremental_available=True, trusted_unedited_ply_available=False
    )
    assert plan.reconstruction == "incremental" and plan.training == "cold"


def test_missing_incremental_capability_is_explicit_full_cold_plan():
    plan = resolve_plan(
        ModelCondition.GOOD, incremental_available=False, trusted_unedited_ply_available=True
    )
    assert plan.reconstruction == "full" and plan.training == "cold"


@pytest.mark.parametrize(
    "relation,count,pixels,expected",
    [
        (CameraRelation.SAME, 1, True, True),
        (CameraRelation.SAME, 2, True, False),
        (CameraRelation.SAME, 1, False, False),
        (CameraRelation.UNSURE, 1, True, False),
        (CameraRelation.DIFFERENT, 1, True, False),
    ],
)
def test_camera_sharing_requires_all_upstream_conditions(relation, count, pixels, expected):
    assert (
        may_reuse_camera(
            relation, source_camera_count=count, working_pixels_and_orientation_match=pixels
        )
        is expected
    )


@pytest.mark.parametrize(
    "reason",
    [
        "oom",
        "device_lost",
        "disk_error",
        "network_error",
        "cancelled",
        "process_exit_101",
    ],
)
def test_resource_failures_are_not_silently_reconstructed(reason):
    assert permitted_fallback(allow_fallback=True, reason=reason, already_attempted=False) is None


@pytest.mark.parametrize(
    "reason,mode",
    [
        ("no_new_registrations", "full_reconstruction"),
        ("coordinate_mismatch", "full_reconstruction"),
        ("invalid_warm_result", "cold_training"),
    ],
)
def test_algorithm_fallback_is_once_and_requires_authorization(reason, mode):
    assert permitted_fallback(allow_fallback=True, reason=reason, already_attempted=False) == mode
    assert permitted_fallback(allow_fallback=False, reason=reason, already_attempted=False) is None
    assert permitted_fallback(allow_fallback=True, reason=reason, already_attempted=True) is None
