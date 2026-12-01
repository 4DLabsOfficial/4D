from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[3] / "scripts" / "compose_stage2_fallback_report.py"


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def compose(
    tmp_path: Path,
    *,
    aligned: bool,
    sfm_registration_ratio: float = 0.9,
    maximum_unregistered_run: int = 4,
) -> dict:
    fallback = tmp_path / "fallback.json"
    sfm = tmp_path / "sfm.json"
    output = tmp_path / "registration.json"
    write_json(
        fallback,
        {
            "worldmirror_seed_images": 32,
            "timings": {"total_seconds": 12.5},
        },
    )
    write_json(
        sfm,
        {
            "pycolmap_version": "4.2.0",
            "pycolmap_cuda": True,
            "input_images": 800,
            "main_map_requested_images": 400,
            "main_map": {"registered_images": 320},
            "registration_recovery": {"attempted": True},
            "remaining_requested_images": 480,
            "registration_ratio": sfm_registration_ratio,
            "temporal_coverage": {
                "leading_unregistered_images": 1,
                "trailing_unregistered_images": 0,
                "maximum_unregistered_run": maximum_unregistered_run,
            },
            "global_bundle_adjustment": {
                "registered_images": 720,
                "points3D": 12345,
            },
            "feature_matching": {"method": "sequential-vocab-tree-loop"},
            "timings": {"total_seconds": 210.0},
        },
    )
    command = [
        sys.executable,
        str(SCRIPT),
        "--fallback-request",
        str(fallback),
        "--sfm-manifest",
        str(sfm),
        "--alignment-log",
        str(tmp_path / "alignment.log"),
        "--output",
        str(output),
    ]
    if aligned:
        alignment = tmp_path / "alignment.json"
        write_json(alignment, {"inliers": 21, "status": "accepted"})
        command.extend(("--alignment-report", str(alignment)))
    subprocess.run(command, check=True)
    return json.loads(output.read_text(encoding="utf-8"))


def test_rejected_global_alignment_uses_verified_sfm_initialization(
    tmp_path: Path,
) -> None:
    report = compose(tmp_path, aligned=False)

    assert report["training_initialization"] == "sfm"
    assert report["worldmirror_initialization_used"] is False
    assert report["main_model_source"] == "independent-two-level-sfm"
    assert report["registered_images"] == 720
    assert report["worldmirror_alignment"]["status"] == "rejected"


def test_accepted_global_alignment_keeps_whole_worldmirror_initialization(
    tmp_path: Path,
) -> None:
    report = compose(tmp_path, aligned=True)

    assert report["training_initialization"] == "ffgs"
    assert report["worldmirror_initialization_used"] is True
    assert (
        report["main_model_source"]
        == "independent-two-level-sfm-aligned-worldmirror"
    )
    assert report["active_worldmirror_seed_images"] == 21
    assert report["worldmirror_alignment"]["status"] == "accepted"


def test_partial_sfm_uses_native_worldmirror_to_preserve_scene_continuity(
    tmp_path: Path,
) -> None:
    report = compose(
        tmp_path,
        aligned=False,
        sfm_registration_ratio=0.54,
        maximum_unregistered_run=161,
    )

    assert report["method"] == "adaptive-native-worldmirror-continuity-gsplat"
    assert report["training_initialization"] == "ffgs"
    assert report["training_dataset"] == "native-worldmirror"
    assert report["worldmirror_initialization_used"] is True
    assert report["main_model_source"] == "single-native-worldmirror"
    assert report["registered_images"] == 32
    assert report["independent_sfm"]["registered_images"] == 720
    assert report["adaptive_fallback"]["sfm_acceptance"]["accepted"] is False


def test_partial_sfm_does_not_override_native_continuity_after_alignment(
    tmp_path: Path,
) -> None:
    report = compose(
        tmp_path,
        aligned=True,
        sfm_registration_ratio=0.54,
        maximum_unregistered_run=161,
    )

    assert report["training_dataset"] == "native-worldmirror"
    assert report["main_model_source"] == "single-native-worldmirror"
    assert report["worldmirror_initialization_used"] is True


def test_stage3_relaxed_gates_accept_aligned_worldmirror_with_longer_sfm_gap(
    tmp_path: Path,
) -> None:
    report = compose(
        tmp_path,
        aligned=True,
        sfm_registration_ratio=0.877,
        maximum_unregistered_run=84,
    )

    assert report["training_initialization"] == "ffgs"
    assert report["training_dataset"] == "independent-two-level-sfm"
    assert report["main_model_source"] == (
        "independent-two-level-sfm-aligned-worldmirror"
    )
    assert report["adaptive_fallback"]["sfm_acceptance"] == {
        "accepted": True,
        "minimum_registration_ratio": 0.55,
        "maximum_missing_run": 160,
    }
