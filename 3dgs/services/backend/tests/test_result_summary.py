from __future__ import annotations

import json
from pathlib import Path

import pytest

from gsplat_service.api import _result_summary
from gsplat_service.models import Job
from gsplat_service.result_summary import load_summary, published_result, reconstruction_result


def make_job(tmp_path: Path, summary: dict) -> Job:
    project = tmp_path / "job"
    project.mkdir()
    (project / "summary.json").write_text(
        json.dumps(summary), encoding="utf-8"
    )
    return Job(
        id="a" * 32,
        owner="researcher",
        upload_id="b" * 32,
        preset="reconstruction",
        project_path=str(project),
    )


@pytest.mark.parametrize(
    ("summary_fields", "expected_path", "expected_scope"),
    [
        (
            {
                "algorithm": "fixed-worldmirror-two-level-register",
                "training_dataset": "fixed-seed-hybrid",
                "training_initialization": "ffgs",
                "worldmirror_initialization_used": True,
            },
            "worldmirror_sfm",
            "real_sfm_views",
        ),
        (
            {
                "algorithm": "adaptive-independent-two-level-sfm-gsplat",
                "training_dataset": "independent-two-level-sfm",
                "training_initialization": "sfm",
                "worldmirror_initialization_used": False,
            },
            "sfm_only",
            "real_sfm_views",
        ),
        (
            {
                "algorithm": "adaptive-native-worldmirror-continuity-gsplat",
                "training_dataset": "native-worldmirror",
                "training_initialization": "ffgs",
                "worldmirror_initialization_used": True,
            },
            "native_worldmirror",
            "worldmirror_views",
        ),
    ],
)
def test_result_summary_exposes_three_product_algorithms(
    tmp_path: Path,
    summary_fields: dict,
    expected_path: str,
    expected_scope: str,
) -> None:
    job = make_job(
        tmp_path,
        {
            **summary_fields,
            "worldmirror_frames": 31,
            "additional_real_frames": 652,
            "training_view_images": 599,
            "registered_images": 599,
            "gaussians": 2_276_645,
            "elapsed_seconds": 1139,
            "validation": {"psnr": 38.2707, "ssim": 0.979115},
            "independent_sfm": {
                "registered_images": 599,
                "registration_ratio": 0.877013,
            },
            "worldmirror_alignment": {"inliers": 6},
        },
    )

    result = _result_summary(job)

    assert result is not None
    assert result.algorithm_path == expected_path
    assert result.validation_scope == expected_scope
    assert result.psnr == pytest.approx(38.2707)
    assert result.ssim == pytest.approx(0.979115)
    assert result.training_views == 599
    assert result.input_images == 683
    assert result.sfm_registration_ratio == pytest.approx(0.877013)
    assert result.alignment_inliers == 6
    assert result.gaussians == 2_276_645
    assert result.elapsed_seconds == 1139


def test_result_summary_ignores_missing_or_invalid_file(tmp_path: Path) -> None:
    missing = Job(
        id="c" * 32,
        owner="researcher",
        upload_id="d" * 32,
        preset="reconstruction",
        project_path=str(tmp_path / "missing"),
    )
    assert _result_summary(missing) is None

    invalid_project = tmp_path / "invalid"
    invalid_project.mkdir()
    (invalid_project / "summary.json").write_text("not-json", encoding="utf-8")
    missing.project_path = str(invalid_project)
    assert _result_summary(missing) is None


@pytest.mark.parametrize("initialization,path,scope", [
    ("worldmirror", "worldmirror_sfm", "real_sfm_views"),
    ("sfm", "sfm_only", "real_sfm_views"),
    ("native-worldmirror", "native_worldmirror", "worldmirror_views"),
])
def test_shared_measurements_roundtrip(initialization, path, scope):
    result = reconstruction_result({
        "algorithm": "worldmirror2-" + initialization,
        "training_initialization": initialization,
        "training_dataset": initialization,
        "worldmirror_frames": 32,
        "additional_real_frames": 120,
        "registered_images": 140,
        "training_view_images": 138,
        "gaussians": 1500000,
        "validation": {"psnr": 29.123, "ssim": .9234, "lpips": .121},
        "elapsed_seconds": 9000,
    })
    assert result.algorithm_path == path
    assert result.validation_scope == scope
    metrics = result.model_dump(exclude={"elapsed_seconds"})
    metrics["processing_seconds"] = 210
    restored = published_result(json.dumps({"metrics": metrics}))
    assert restored.psnr == result.psnr
    assert restored.training_views == 138
    assert restored.input_images == 152
    assert restored.elapsed_seconds == 210
    del metrics["processing_seconds"]
    assert published_result(json.dumps({"metrics": metrics})).elapsed_seconds is None


@pytest.mark.parametrize("body", [None, "{", "[]", "{}", '{"metrics":null}',
    '{"metrics":{"algorithm_version":"wm","gaussian_count":1500000,"duration_sec":800}}'])
def test_old_or_invalid_callback_is_not_fabricated(body):
    assert published_result(body) is None


def test_invalid_measurements_stay_missing(tmp_path):
    summary = {
        "validation": {"psnr": float("nan"), "ssim": True, "lpips": float("inf")},
        "gaussians": False,
    }
    result = reconstruction_result(summary)
    assert result.psnr is result.ssim is result.lpips is result.gaussians is None
    path = tmp_path / "summary.json"
    path.write_text("[]")
    assert load_summary(path) is None
    path.write_text("{" + " " * (2 * 1024 * 1024))
    assert load_summary(path) is None
