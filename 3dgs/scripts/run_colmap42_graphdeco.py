#!/usr/bin/env python3
"""Prepare a Graphdeco-compatible COLMAP dataset with PyCOLMAP 4.2 CUDA.

The reconstruction stages remain compatible with Graphdeco's ``convert.py``:

1. single-camera OPENCV SIFT feature extraction;
2. either exhaustive matching, or sequential matching with vocabulary-tree
   loop detection for long phone videos;
3. incremental mapping with the same global BA tolerance override;
4. COLMAP image undistortion and ``sparse/0`` layout normalization.

No keyframe selection, alternate mapper, pose filtering, or fallback matcher
is performed here. The default component policy remains Graphdeco-compatible
model 0. The scene pipeline may explicitly select the largest reconstructed
component so a smaller model created first by the incremental mapper does not
silently replace the main capture.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import time
from pathlib import Path

EXPECTED_PYCOLMAP_VERSION = "4.2.0"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-path", required=True, type=Path)
    parser.add_argument("--camera", default="OPENCV")
    parser.add_argument("--gpu-index", default="0")
    parser.add_argument(
        "--matching-method",
        choices=("exhaustive", "sequential-loop"),
        default="exhaustive",
        help=(
            "Use Graphdeco-compatible exhaustive matching, or bounded "
            "sequential matching with vocabulary-tree loop detection"
        ),
    )
    parser.add_argument("--vocab-tree-path", type=Path)
    parser.add_argument("--sequential-overlap", type=int, default=30)
    parser.add_argument("--loop-detection-period", type=int, default=10)
    parser.add_argument("--loop-detection-num-images", type=int, default=50)
    parser.add_argument("--loop-detection-min-index-distance", type=int, default=30)
    parser.add_argument(
        "--loop-detection-num-threads",
        type=int,
        default=8,
        help="Bound vocabulary-tree indexing threads to avoid BLAS oversubscription",
    )
    parser.add_argument(
        "--resume-matching",
        action="store_true",
        help="Reuse an extracted feature database and resume the selected matcher",
    )
    parser.add_argument(
        "--component-policy",
        choices=("model0", "largest"),
        default="model0",
        help=(
            "Select model 0 for strict Graphdeco compatibility, or the component "
            "with the most registered images for production scene reconstruction"
        ),
    )
    parser.add_argument(
        "--ba-backend",
        choices=("cpu-ceres", "gpu-ceres", "gpu-caspar"),
        default="cpu-ceres",
        help=(
            "Bundle-adjustment execution mode. GPU Ceres preserves the Ceres "
            "solver while moving supported linear algebra to CUDA; Caspar is "
            "the experimental COLMAP GPU backend."
        ),
    )
    parser.add_argument(
        "--ba-gpu-index",
        default="0",
        help="CUDA-visible GPU index used by GPU bundle adjustment",
    )
    return parser.parse_args()


def database_pair_counts(database_path: Path) -> dict[str, int]:
    with sqlite3.connect(database_path) as database:
        matched_pairs = int(
            database.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        )
        verified_pairs = int(
            database.execute(
                "SELECT COUNT(*) FROM two_view_geometries WHERE rows > 0"
            ).fetchone()[0]
        )
    return {"matched_pairs": matched_pairs, "verified_pairs": verified_pairs}


def main() -> None:
    args = parse_args()
    source_path = args.source_path.resolve()
    image_path = source_path / "input"
    distorted_path = source_path / "distorted"
    database_path = distorted_path / "database.db"
    mapper_path = distorted_path / "sparse"

    if not image_path.is_dir():
        raise SystemExit(f"Input image directory is unavailable: {image_path}")
    vocab_tree_path: Path | None = None
    if args.matching_method == "sequential-loop":
        if args.vocab_tree_path is None:
            raise SystemExit("sequential-loop matching requires --vocab-tree-path")
        vocab_tree_path = args.vocab_tree_path.resolve()
        if not vocab_tree_path.is_file():
            raise SystemExit(f"Vocabulary tree is unavailable: {vocab_tree_path}")
        if (
            args.sequential_overlap < 1
            or args.loop_detection_period < 1
            or args.loop_detection_num_images < 1
            or args.loop_detection_min_index_distance < 0
            or args.loop_detection_num_threads < 1
        ):
            raise SystemExit("Sequential and loop-detection options are invalid")
    if args.resume_matching:
        if not database_path.is_file() or not mapper_path.is_dir():
            raise SystemExit(
                f"Cannot resume without an extracted database and mapper path: {source_path}"
            )
        if any(mapper_path.iterdir()) or (source_path / "images").exists():
            raise SystemExit(
                f"Cannot resume after incremental mapping has started: {source_path}"
            )
    elif (
        database_path.exists()
        or mapper_path.exists()
        or (source_path / "images").exists()
    ):
        raise SystemExit(f"Refusing to overwrite an existing COLMAP run: {source_path}")

    try:
        import pycolmap
    except ImportError as exc:
        raise SystemExit("PyCOLMAP 4.2 is required") from exc

    if pycolmap.__version__ != EXPECTED_PYCOLMAP_VERSION:
        raise SystemExit(
            f"Expected PyCOLMAP {EXPECTED_PYCOLMAP_VERSION}, got {pycolmap.__version__}"
        )
    if not bool(getattr(pycolmap, "has_cuda", False)):
        raise SystemExit("CUDA-enabled PyCOLMAP 4.2 is required")

    if not args.resume_matching:
        distorted_path.mkdir(parents=True)
        mapper_path.mkdir()

    timings: dict[str, float] = {}
    started = time.perf_counter()

    reader_options = pycolmap.ImageReaderOptions()
    reader_options.camera_model = args.camera
    extraction_options = pycolmap.FeatureExtractionOptions()
    extraction_options.use_gpu = True
    extraction_options.gpu_index = args.gpu_index

    if args.resume_matching:
        timings["feature_extraction_seconds"] = 0.0
        print(
            "COLMAP 4.2 resuming the selected matcher from the existing database",
            flush=True,
        )
    else:
        print(
            f"COLMAP 4.2 CUDA feature extraction: camera={args.camera}, "
            f"gpu_index={args.gpu_index}",
            flush=True,
        )
        stage_started = time.perf_counter()
        pycolmap.extract_features(
            database_path=database_path,
            image_path=image_path,
            camera_mode=pycolmap.CameraMode.SINGLE,
            reader_options=reader_options,
            extraction_options=extraction_options,
            device=pycolmap.Device.cuda,
        )
        timings["feature_extraction_seconds"] = time.perf_counter() - stage_started

    matching_options = pycolmap.FeatureMatchingOptions()
    matching_options.use_gpu = True
    matching_options.gpu_index = args.gpu_index
    stage_started = time.perf_counter()
    if args.matching_method == "exhaustive":
        print(
            f"COLMAP 4.2 CUDA exhaustive matching: gpu_index={args.gpu_index}",
            flush=True,
        )
        pycolmap.match_exhaustive(
            database_path=database_path,
            matching_options=matching_options,
            pairing_options=pycolmap.ExhaustivePairingOptions(),
            device=pycolmap.Device.cuda,
        )
        matching_manifest: dict[str, object] = {"method": "exhaustive"}
    else:
        assert vocab_tree_path is not None
        pairing_options = pycolmap.SequentialPairingOptions()
        pairing_options.overlap = args.sequential_overlap
        pairing_options.quadratic_overlap = True
        pairing_options.loop_detection = True
        pairing_options.loop_detection_period = args.loop_detection_period
        pairing_options.loop_detection_num_images = args.loop_detection_num_images
        pairing_options.loop_detection_min_index_distance = (
            args.loop_detection_min_index_distance
        )
        pairing_options.num_threads = args.loop_detection_num_threads
        pairing_options.vocab_tree_path = vocab_tree_path
        print(
            "COLMAP 4.2 CUDA sequential matching with vocabulary-tree loop "
            f"detection: gpu_index={args.gpu_index}, "
            f"overlap={args.sequential_overlap}, "
            f"loop_period={args.loop_detection_period}, "
            f"loop_images={args.loop_detection_num_images}, "
            f"loop_min_distance={args.loop_detection_min_index_distance}, "
            f"loop_threads={args.loop_detection_num_threads}",
            flush=True,
        )
        pycolmap.match_sequential(
            database_path=database_path,
            matching_options=matching_options,
            pairing_options=pairing_options,
            device=pycolmap.Device.cuda,
        )
        matching_manifest = {
            "method": "sequential-vocab-tree-loop",
            "sequential_overlap": args.sequential_overlap,
            "quadratic_overlap": True,
            "loop_detection": True,
            "loop_detection_period": args.loop_detection_period,
            "loop_detection_num_images": args.loop_detection_num_images,
            "loop_detection_min_index_distance": (
                args.loop_detection_min_index_distance
            ),
            "loop_detection_num_threads": args.loop_detection_num_threads,
            "vocab_tree_path": str(vocab_tree_path),
        }
    timings["feature_matching_seconds"] = time.perf_counter() - stage_started
    matching_manifest.update(database_pair_counts(database_path))

    mapping_options = pycolmap.IncrementalPipelineOptions()
    mapping_options.ba_global_function_tolerance = 1e-6
    if args.ba_backend != "cpu-ceres":
        mapping_options.ba_use_gpu = True
        mapping_options.ba_gpu_index = args.ba_gpu_index
    if args.ba_backend == "gpu-caspar":
        mapping_options.ba_local_backend = pycolmap.BundleAdjustmentBackend.CASPAR
        mapping_options.ba_global_backend = pycolmap.BundleAdjustmentBackend.CASPAR
    registered_count = 0

    def initial_image_pair_callback() -> None:
        nonlocal registered_count
        registered_count = 2
        print(f"Registering image #0 ({registered_count})", flush=True)

    def next_image_callback() -> None:
        nonlocal registered_count
        registered_count += 1
        print(f"Registering image #0 ({registered_count})", flush=True)

    print(
        "COLMAP 4.2 incremental mapping: "
        f"ba_backend={args.ba_backend}, ba_gpu_index={args.ba_gpu_index}",
        flush=True,
    )
    stage_started = time.perf_counter()
    reconstructions = pycolmap.incremental_mapping(
        database_path=database_path,
        image_path=image_path,
        output_path=mapper_path,
        options=mapping_options,
        initial_image_pair_callback=initial_image_pair_callback,
        next_image_callback=next_image_callback,
    )
    timings["incremental_mapping_seconds"] = time.perf_counter() - stage_started
    if not reconstructions:
        raise SystemExit("COLMAP 4.2 incremental mapping produced no reconstruction")

    reconstruction_stats = []
    for model_id, reconstruction in sorted(reconstructions.items()):
        reconstruction_stats.append(
            {
                "model_id": int(model_id),
                "registered_images": int(reconstruction.num_reg_images()),
                "points3D": int(reconstruction.num_points3D()),
            }
        )
        print(
            f"Model {model_id}: registered_images={reconstruction.num_reg_images()}, "
            f"points3D={reconstruction.num_points3D()}",
            flush=True,
        )

    if args.component_policy == "model0":
        selected_model_id = 0
        if selected_model_id not in reconstructions:
            raise SystemExit("COLMAP 4.2 did not create the expected model 0")
    else:
        selected_model_id = max(
            reconstructions,
            key=lambda model_id: (
                reconstructions[model_id].num_reg_images(),
                reconstructions[model_id].num_points3D(),
                -int(model_id),
            ),
        )
    selected_reconstruction = reconstructions[selected_model_id]
    selected_model_path = mapper_path / str(selected_model_id)
    if not selected_model_path.is_dir():
        raise SystemExit(f"selected COLMAP model is unavailable: {selected_model_path}")
    print(
        f"Selected model {selected_model_id}: "
        f"registered_images={selected_reconstruction.num_reg_images()}, "
        f"points3D={selected_reconstruction.num_points3D()}, "
        f"policy={args.component_policy}",
        flush=True,
    )

    print("COLMAP 4.2 image undistortion", flush=True)
    stage_started = time.perf_counter()
    pycolmap.undistort_images(
        output_path=source_path,
        input_path=selected_model_path,
        image_path=image_path,
        output_type="COLMAP",
    )
    timings["image_undistortion_seconds"] = time.perf_counter() - stage_started

    sparse_path = source_path / "sparse"
    normalized_model_path = sparse_path / "0"
    normalized_model_path.mkdir(exist_ok=True)
    for item in list(sparse_path.iterdir()):
        if item.name == "0":
            continue
        shutil.move(str(item), normalized_model_path / item.name)

    for required in ("cameras.bin", "images.bin", "points3D.bin"):
        if not (normalized_model_path / required).is_file():
            raise SystemExit(f"Undistorted model is missing {required}")

    timings["total_seconds"] = time.perf_counter() - started
    manifest = {
        "pycolmap_version": pycolmap.__version__,
        "pycolmap_cuda": bool(pycolmap.has_cuda),
        "feature_extraction": {
            "device": "cuda",
            "gpu_index": args.gpu_index,
            "camera_mode": "SINGLE",
            "camera_model": args.camera,
            "resumed": args.resume_matching,
        },
        "feature_matching": {
            "device": "cuda",
            "gpu_index": args.gpu_index,
            **matching_manifest,
        },
        "mapping": {
            "method": "incremental",
            "ba_global_function_tolerance": 1e-6,
            "ba_backend": args.ba_backend,
            "ba_use_gpu": bool(mapping_options.ba_use_gpu),
            "ba_gpu_index": str(mapping_options.ba_gpu_index),
            "component_policy": args.component_policy,
            "selected_model_id": int(selected_model_id),
            "selected_registered_images": int(selected_reconstruction.num_reg_images()),
            "selected_points3D": int(selected_reconstruction.num_points3D()),
        },
        "reconstructions": reconstruction_stats,
        "timings": timings,
    }
    manifest_path = source_path / "colmap42_cuda_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
