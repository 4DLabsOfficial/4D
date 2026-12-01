"""The same reconstruction measurements for local API and cloud callbacks."""

from __future__ import annotations

import json
from pathlib import Path

from .schemas import ReconstructionResultRead


def finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def integer(value: object) -> int | None:
    number = finite_number(value)
    return int(number) if number is not None and number >= 0 else None


def load_summary(path: Path) -> dict | None:
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return None
        summary = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return summary if isinstance(summary, dict) else None


def reconstruction_result(summary: dict) -> ReconstructionResultRead:
    # Keep the existing local API interpretation, not a second cloud-specific
    # estimator. These numbers come from the completed training summary.
    method = str(summary.get("algorithm") or "unknown")
    training_dataset = str(summary.get("training_dataset") or "")
    training_initialization = str(summary.get("training_initialization") or "")
    if training_dataset == "native-worldmirror" or "native-worldmirror" in method:
        algorithm_path = "native_worldmirror"
        validation_scope = "worldmirror_views"
    elif (
        summary.get("worldmirror_initialization_used") is False or training_initialization == "sfm"
    ):
        algorithm_path = "sfm_only"
        validation_scope = "real_sfm_views"
    else:
        algorithm_path = "worldmirror_sfm"
        validation_scope = "real_sfm_views"

    if summary.get("validation_is_held_out") is False:
        validation_scope = "fitted_training_views"

    validation = summary.get("validation")
    validation = validation if isinstance(validation, dict) else {}
    independent_sfm = summary.get("independent_sfm")
    independent_sfm = independent_sfm if isinstance(independent_sfm, dict) else {}
    alignment = summary.get("worldmirror_alignment")
    alignment = alignment if isinstance(alignment, dict) else {}
    worldmirror_frames = integer(summary.get("worldmirror_frames"))
    additional_frames = integer(summary.get("additional_real_frames"))
    input_images = (
        worldmirror_frames + additional_frames
        if worldmirror_frames is not None and additional_frames is not None
        else None
    )
    training_views = integer(summary.get("training_view_images", summary.get("registered_images")))
    sfm_registered = integer(independent_sfm.get("registered_images"))
    sfm_ratio = finite_number(independent_sfm.get("registration_ratio"))
    if sfm_registered is None and algorithm_path != "native_worldmirror":
        sfm_registered = integer(summary.get("registered_images"))
    if sfm_ratio is None and sfm_registered is not None and input_images:
        sfm_ratio = sfm_registered / input_images

    return ReconstructionResultRead(
        algorithm_path=algorithm_path,
        algorithm=method,
        validation_scope=validation_scope,
        psnr=finite_number(validation.get("psnr")),
        ssim=finite_number(validation.get("ssim")),
        lpips=finite_number(validation.get("lpips")),
        training_views=training_views,
        input_images=input_images,
        sfm_registered_images=sfm_registered,
        sfm_registration_ratio=sfm_ratio,
        alignment_inliers=integer(alignment.get("inliers")),
        gaussians=integer(summary.get("gaussians", validation.get("num_GS"))),
        elapsed_seconds=finite_number(summary.get("elapsed_seconds")),
    )


def published_result(output_json: str | None) -> ReconstructionResultRead | None:
    """Read only our small persisted callback measurements after files are purged."""
    if not output_json or len(output_json) > 2 * 1024 * 1024:
        return None
    try:
        body = json.loads(output_json)
        metrics = body.get("metrics") if isinstance(body, dict) else None
        if not isinstance(metrics, dict):
            return None
        # Old callbacks do not include a measured algorithm path/quality. Do
        # not manufacture one from algorithm_version or a Gaussian count.
        if not all(metrics.get(key) for key in ("algorithm", "algorithm_path", "validation_scope")):
            return None
        result = ReconstructionResultRead.model_validate(metrics)
        result.elapsed_seconds = finite_number(metrics.get("processing_seconds"))
        return result
    except (ValueError, TypeError):
        return None
