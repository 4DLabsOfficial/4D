#!/usr/bin/env python3
"""Unified PyCOLMAP structure-from-motion preprocessing for video 3DGS.

The pipeline uses one CUDA-enabled PyCOLMAP release for SIFT extraction,
COLMAP's official video-oriented sequential matcher with built-in vocabulary-
tree loop detection, and integrated GLOMAP.  Registration, reprojection, and
trajectory statistics are advisory diagnostics only: they do not reject or
modify GLOMAP's largest connected reconstruction.  Exhaustive matching and the
legacy incremental COLMAP mapper are deliberately unavailable.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

PIPELINE_VERSION = "pycolmap-4.2-glomap-adaptive-keyframes-v2"
FRAME_NUMBER = re.compile(r"(\d+)(?!.*\d)")


@dataclass(frozen=True)
class PoseSample:
    name: str
    ordinal: int
    center: tuple[float, float, float]
    rotation: tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
    ]


def emit_event(progress: float, message: str) -> None:
    print(f"@@GSPLAT_EVENT\tcolmap\t{progress:.1f}\t{message}", flush=True)


def quantile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1.0 - weight) + ordered[upper] * weight)


def rotation_distance_degrees(
    first: Sequence[Sequence[float]], second: Sequence[Sequence[float]]
) -> float:
    # trace(R2 R1^T) is the Frobenius inner product of the two rotations.
    trace = sum(second[row][column] * first[row][column] for row in range(3) for column in range(3))
    cosine = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
    return math.degrees(math.acos(cosine))


def trajectory_metrics(
    samples: Sequence[PoseSample],
    *,
    max_step_ratio: float,
    max_rotation_degrees: float,
) -> dict[str, Any]:
    if len(samples) < 2:
        return {
            "edges": 0,
            "median_step_per_frame": 0.0,
            "p90_step_per_frame": 0.0,
            "max_step_per_frame": 0.0,
            "step_threshold": 0.0,
            "max_rotation_degrees_per_frame": 0.0,
            "max_frame_gap": 0,
            "suspicious_edges": [],
        }

    ordered = sorted(samples, key=lambda sample: (sample.ordinal, sample.name))
    edges: list[dict[str, Any]] = []
    for first, second in pairwise(ordered):
        raw_gap = second.ordinal - first.ordinal
        frame_gap = raw_gap if raw_gap > 0 else 1
        distance = math.sqrt(
            sum((second.center[index] - first.center[index]) ** 2 for index in range(3))
        )
        angle = rotation_distance_degrees(first.rotation, second.rotation)
        edges.append(
            {
                "from": first.name,
                "to": second.name,
                "frame_gap": frame_gap,
                "step": distance,
                "step_per_frame": distance / frame_gap,
                "rotation_degrees": angle,
                "rotation_degrees_per_frame": angle / frame_gap,
            }
        )

    positive_steps = [edge["step_per_frame"] for edge in edges if edge["step_per_frame"] > 1e-12]
    median_step = float(median(positive_steps)) if positive_steps else 0.0
    p90_step = quantile(positive_steps, 0.9)
    # The median catches a single branch jump; p90 keeps naturally uneven but
    # still smooth handheld motion from being over-penalized.
    step_threshold = max(median_step * max_step_ratio, p90_step * 4.0, 1e-12)

    suspicious = []
    for edge in edges:
        translation_bad = edge["step_per_frame"] > step_threshold
        rotation_bad = edge["rotation_degrees_per_frame"] > max_rotation_degrees
        if translation_bad or rotation_bad:
            suspicious.append(
                {
                    **edge,
                    "translation_bad": translation_bad,
                    "rotation_bad": rotation_bad,
                    "step_ratio": (
                        edge["step_per_frame"] / median_step
                        if median_step > 1e-12
                        else None
                    ),
                }
            )

    return {
        "edges": len(edges),
        "median_step_per_frame": median_step,
        "p90_step_per_frame": p90_step,
        "max_step_per_frame": max(edge["step_per_frame"] for edge in edges),
        "step_threshold": step_threshold,
        "max_rotation_degrees_per_frame": max(
            edge["rotation_degrees_per_frame"] for edge in edges
        ),
        "max_frame_gap": max(edge["frame_gap"] for edge in edges),
        "suspicious_edges": suspicious,
    }


def reconstruction_diagnostics(
    samples: Sequence[PoseSample],
    *,
    total_images: int,
    sparse_points: int,
    mean_reprojection_error: float,
    min_registration_ratio: float,
    min_sparse_points: int,
    max_reprojection_error: float,
    max_step_ratio: float,
    max_rotation_degrees: float,
) -> dict[str, Any]:
    registered_images = len(samples)
    registration_ratio = registered_images / total_images if total_images else 0.0
    trajectory = trajectory_metrics(
        samples,
        max_step_ratio=max_step_ratio,
        max_rotation_degrees=max_rotation_degrees,
    )
    warnings: list[str] = []
    if registration_ratio < min_registration_ratio:
        warnings.append(
            f"registration ratio {registration_ratio:.3f} is below {min_registration_ratio:.3f}"
        )
    if sparse_points < min_sparse_points:
        warnings.append(f"sparse point count {sparse_points} is below {min_sparse_points}")
    if not math.isfinite(mean_reprojection_error):
        warnings.append("mean reprojection error is not finite")
    elif mean_reprojection_error > max_reprojection_error:
        warnings.append(
            f"mean reprojection error {mean_reprojection_error:.3f}px exceeds "
            f"{max_reprojection_error:.3f}px"
        )
    if trajectory["suspicious_edges"]:
        warnings.append(
            f"detected {len(trajectory['suspicious_edges'])} implausible temporal pose edge(s)"
        )

    return {
        "advisory_only": True,
        "warnings": warnings,
        "total_images": total_images,
        "registered_images": registered_images,
        "registration_ratio": registration_ratio,
        "sparse_points": sparse_points,
        "mean_reprojection_error": mean_reprojection_error,
        "thresholds": {
            "min_registration_ratio": min_registration_ratio,
            "min_sparse_points": min_sparse_points,
            "max_reprojection_error": max_reprojection_error,
            "max_step_ratio": max_step_ratio,
            "max_rotation_degrees_per_frame": max_rotation_degrees,
        },
        "trajectory": trajectory,
    }


def frame_ordinal(name: str, fallback: int) -> int:
    match = FRAME_NUMBER.search(Path(name).stem)
    return int(match.group(1)) if match else fallback


def samples_from_reconstruction(reconstruction: Any) -> list[PoseSample]:
    images = [reconstruction.image(image_id) for image_id in reconstruction.reg_image_ids()]
    images.sort(key=lambda image: image.name)
    samples: list[PoseSample] = []
    for fallback, image in enumerate(images):
        pose = image.cam_from_world()
        center_values = pose.inverse().translation
        rotation_values = pose.rotation.matrix()
        samples.append(
            PoseSample(
                name=image.name,
                ordinal=frame_ordinal(image.name, fallback),
                center=tuple(float(center_values[index]) for index in range(3)),
                rotation=tuple(
                    tuple(float(rotation_values[row, column]) for column in range(3))
                    for row in range(3)
                ),
            )
        )
    return samples


def diagnose_reconstruction(
    reconstruction: Any,
    total_images: int,
    args: argparse.Namespace,
) -> dict[str, Any]:
    return reconstruction_diagnostics(
        samples_from_reconstruction(reconstruction),
        total_images=total_images,
        sparse_points=reconstruction.num_points3D(),
        mean_reprojection_error=float(reconstruction.compute_mean_reprojection_error()),
        min_registration_ratio=args.min_registration_ratio,
        min_sparse_points=args.min_sparse_points,
        max_reprojection_error=args.max_reprojection_error,
        max_step_ratio=args.max_step_ratio,
        max_rotation_degrees=args.max_rotation_degrees,
    )


def best_reconstruction(reconstructions: Iterable[Any]) -> Any:
    choices = list(reconstructions)
    if not choices:
        raise RuntimeError("mapper produced no readable COLMAP reconstruction")
    return max(choices, key=lambda item: (item.num_reg_images(), item.num_points3D()))


def extract_and_match_video(
    pycolmap: Any,
    database_path: Path,
    image_path: Path,
    args: argparse.Namespace,
) -> str:
    """Extract and match with the official single-pass PyCOLMAP video flow."""
    use_gpu = bool(args.use_gpu)
    device = pycolmap.Device.cuda if use_gpu else pycolmap.Device.cpu

    reader_options = pycolmap.ImageReaderOptions()
    reader_options.camera_model = args.camera_model
    extraction_options = pycolmap.FeatureExtractionOptions()
    extraction_options.num_threads = args.num_threads
    extraction_options.use_gpu = use_gpu
    extraction_options.gpu_index = "0" if use_gpu else "-1"

    emit_event(2.0, "Extracting SIFT features with PyCOLMAP 4.2 CUDA")
    pycolmap.extract_features(
        database_path=database_path,
        image_path=image_path,
        camera_mode=pycolmap.CameraMode.SINGLE,
        reader_options=reader_options,
        extraction_options=extraction_options,
        device=device,
    )

    matching_options = pycolmap.FeatureMatchingOptions()
    matching_options.num_threads = args.num_threads
    matching_options.use_gpu = use_gpu
    matching_options.gpu_index = "0" if use_gpu else "-1"
    pairing_options = pycolmap.SequentialPairingOptions()
    pairing_options.num_threads = args.num_threads
    pairing_options.overlap = args.sequential_overlap
    pairing_options.quadratic_overlap = True

    pipeline_name = "pycolmap-sequential-global"
    if args.vocab_tree_path is not None:
        pairing_options.loop_detection = True
        pairing_options.loop_detection_period = args.loop_detection_period
        pairing_options.loop_detection_num_images = args.loop_detection_num_images
        pairing_options.loop_detection_num_images_after_verification = (
            args.loop_detection_num_images_after_verification
        )
        pairing_options.vocab_tree_path = args.vocab_tree_path
        pipeline_name = "pycolmap-sequential-loop-global"
        emit_event(22.0, "Running native sequential video matching with vocabulary-tree loop detection")
    else:
        emit_event(22.0, "Matching features on the GPU in video order")

    pycolmap.match_sequential(
        database_path=database_path,
        matching_options=matching_options,
        pairing_options=pairing_options,
        device=device,
    )
    return pipeline_name


def run_fast_global(
    pycolmap: Any,
    database_path: Path,
    image_path: Path,
    output_path: Path,
    num_threads: int,
) -> Any:
    emit_event(38.0, "Calibrating camera intrinsics and the view graph for global mapping")
    if not pycolmap.calibrate_view_graph(database_path):
        raise RuntimeError("view-graph calibration failed")

    options = pycolmap.GlobalPipelineOptions()
    options.num_threads = num_threads
    options.multiple_models = True
    options.min_model_size = 3
    options.random_seed = 0
    options.mapper.random_seed = 0
    options.mapper.num_threads = num_threads
    options.mapper.rotation_averaging.random_seed = 0
    options.mapper.global_positioning.random_seed = 0
    options.mapper.retriangulation.random_seed = 0
    # The official pycolmap-cuda12 4.2 wheel accelerates SIFT and matching, but
    # its Ceres build has neither CUDA nor cuDSS and Caspar is not compiled in.
    # Select its supported CPU solver explicitly instead of requesting a GPU
    # backend that only logs a fallback at runtime.
    options.mapper.bundle_adjustment.backend = pycolmap.BundleAdjustmentBackend.CERES
    options.mapper.global_positioning.use_gpu = False
    options.mapper.global_positioning.gpu_index = "-1"
    options.mapper.bundle_adjustment.ceres.use_gpu = False
    options.mapper.bundle_adjustment.ceres.gpu_index = "-1"
    options.mapper.bundle_adjustment.ceres.solver_options.num_threads = num_threads
    options.mapper.ba_gpu_index = "-1"

    output_path.mkdir(parents=True, exist_ok=True)
    emit_event(45.0, "Running GLOMAP global camera localization and bundle adjustment")
    reconstructions = pycolmap.global_mapping(
        database_path,
        image_path,
        output_path,
        options=options,
    )
    return best_reconstruction(reconstructions.values())


def write_selected_model(reconstruction: Any, output_path: Path) -> None:
    if output_path.exists():
        raise RuntimeError(f"refusing to overwrite selected model: {output_path}")
    output_path.mkdir(parents=True)
    reconstruction.write(output_path)


def normalize_undistorted_sparse(dataset: Path) -> Path:
    sparse = dataset / "sparse"
    zero = sparse / "0"
    zero.mkdir(parents=True, exist_ok=True)
    for item in list(sparse.iterdir()):
        if item.name == "0":
            continue
        destination = zero / item.name
        if destination.exists():
            raise RuntimeError(f"duplicate undistorted model entry: {destination}")
        shutil.move(str(item), str(destination))
    return zero


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--camera-model", default="OPENCV")
    parser.add_argument("--mode", choices=("global",), default="global")
    parser.add_argument("--sequential-overlap", type=int, default=30)
    parser.add_argument("--vocab-tree-path", type=Path)
    parser.add_argument("--loop-detection-period", type=int, default=10)
    parser.add_argument("--loop-detection-num-images", type=int, default=50)
    parser.add_argument(
        "--loop-detection-num-images-after-verification", type=int, default=0
    )
    parser.add_argument("--use-gpu", type=int, choices=(0, 1), default=1)
    parser.add_argument("--num-threads", type=int, default=24)
    parser.add_argument("--min-registration-ratio", type=float, default=0.6)
    parser.add_argument("--min-sparse-points", type=int, default=1000)
    parser.add_argument("--max-reprojection-error", type=float, default=2.5)
    parser.add_argument("--max-step-ratio", type=float, default=12.0)
    parser.add_argument("--max-rotation-degrees", type=float, default=45.0)
    return parser


def parse_args() -> argparse.Namespace:
    return build_parser().parse_args()


def main() -> None:
    args = parse_args()
    started = time.monotonic()
    dataset = args.dataset.resolve()
    image_path = dataset / "input"
    distorted = dataset / "distorted"
    database_path = distorted / "database.db"
    report_path = dataset / "sfm_report.json"
    keyframe_selection_path = dataset / "keyframe_selection.json"

    if args.vocab_tree_path is not None and not args.vocab_tree_path.is_file():
        raise SystemExit(f"COLMAP vocabulary tree not found: {args.vocab_tree_path}")
    if args.loop_detection_period < 1:
        raise SystemExit("loop-detection-period must be at least 1")
    if args.loop_detection_num_images < 1:
        raise SystemExit("loop-detection-num-images must be at least 1")
    if not 0 <= args.loop_detection_num_images_after_verification <= args.loop_detection_num_images:
        raise SystemExit(
            "loop-detection-num-images-after-verification must be between 0 and "
            "loop-detection-num-images"
        )
    if args.num_threads < 1:
        raise SystemExit("num-threads must be at least 1")
    if not image_path.is_dir():
        raise SystemExit(f"extracted input frames not found: {image_path}")
    image_files = sorted(path for path in image_path.iterdir() if path.is_file())
    if len(image_files) < 10:
        raise SystemExit(f"too few input frames for SfM: {len(image_files)}")

    keyframe_selection = None
    if keyframe_selection_path.is_file():
        try:
            keyframe_selection = json.loads(
                keyframe_selection_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"invalid keyframe selection manifest: {exc}") from exc

    try:
        import pycolmap
    except ImportError as exc:
        raise SystemExit("pycolmap is required for GLOMAP SfM") from exc
    version = tuple(int(part) for part in pycolmap.__version__.split(".")[:2])
    if version != (4, 2) or not hasattr(pycolmap, "global_mapping"):
        raise SystemExit(
            "pycolmap 4.2.x with integrated GLOMAP is required; "
            f"got {pycolmap.__version__}"
        )
    if args.use_gpu and not bool(getattr(pycolmap, "has_cuda", False)):
        raise SystemExit(
            "CUDA-enabled PyCOLMAP is required; install pycolmap-cuda12==4.2.0 "
            "in the isolated SfM environment"
        )

    distorted.mkdir(parents=True, exist_ok=False)
    attempts: list[dict[str, Any]] = []
    selected_pipeline: str | None = None
    selected_reconstruction: Any | None = None

    pipeline_name = extract_and_match_video(
        pycolmap,
        database_path,
        image_path,
        args,
    )
    try:
        reconstruction = run_fast_global(
            pycolmap,
            database_path,
            image_path,
            distorted / "sparse_global",
            args.num_threads,
        )
        diagnostics = diagnose_reconstruction(reconstruction, len(image_files), args)
        attempts.append({"pipeline": pipeline_name, "diagnostics": diagnostics})
        selected_pipeline = pipeline_name
        selected_reconstruction = reconstruction
        for warning in diagnostics["warnings"]:
            print(f"GLOMAP diagnostic warning (non-blocking): {warning}", flush=True)
        emit_event(
            88.0,
            "GLOMAP mapping complete. The largest connected model registered "
            f"{diagnostics['registered_images']}/{len(image_files)} frames",
        )
    except Exception as exc:  # noqa: BLE001 - preserve native pycolmap failure in report
        attempts.append(
            {
                "pipeline": pipeline_name,
                "error": str(exc),
            }
        )
        print(f"GLOMAP reconstruction failed: {exc}", flush=True)

    report: dict[str, Any] = {
        "schema_version": 1,
        "pipeline_version": PIPELINE_VERSION,
        "pycolmap_version": pycolmap.__version__,
        "pycolmap_cuda": bool(getattr(pycolmap, "has_cuda", False)),
        "glomap_bundle_adjustment_backend": "CERES_CPU",
        "requested_mode": args.mode,
        "keyframe_selection": keyframe_selection,
        "matching": {
            "api": "pycolmap.match_sequential",
            "feature_type": "SIFT",
            "use_gpu": bool(args.use_gpu),
            "num_threads": args.num_threads,
            "sequential_overlap": args.sequential_overlap,
            "built_in_loop_detection": args.vocab_tree_path is not None,
            "loop_detection_period": args.loop_detection_period,
            "loop_detection_num_images": args.loop_detection_num_images,
            "loop_detection_num_images_after_verification": (
                args.loop_detection_num_images_after_verification
            ),
            "diagnostics_are_advisory": True,
        },
        "selected_pipeline": selected_pipeline,
        "input_images": len(image_files),
        "attempts": attempts,
        "wall_seconds_before_undistortion": time.monotonic() - started,
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if selected_reconstruction is None or selected_pipeline is None:
        raise SystemExit(
            "GLOMAP did not produce a usable reconstruction; legacy COLMAP fallback is disabled"
        )

    selected_model = distorted / "sparse" / "0"
    write_selected_model(selected_reconstruction, selected_model)
    emit_event(92.0, "Undistorting images and preparing the gsplat dataset")
    pycolmap.undistort_images(
        output_path=dataset,
        input_path=selected_model,
        image_path=image_path,
        output_type="COLMAP",
    )
    undistorted_model = normalize_undistorted_sparse(dataset)
    final_reconstruction = pycolmap.Reconstruction(undistorted_model)
    final_diagnostics = diagnose_reconstruction(final_reconstruction, len(image_files), args)

    report.update(
        {
            "final_diagnostics": final_diagnostics,
            "wall_seconds": time.monotonic() - started,
        }
    )
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    registered_images = len(samples_from_reconstruction(final_reconstruction))
    emit_event(
        100.0,
        f"Camera reconstruction complete ({selected_pipeline}): registered {registered_images}/{len(image_files)} frames",
    )
    print(
        json.dumps(
            {"selected_pipeline": selected_pipeline, "diagnostics": final_diagnostics},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
