#!/usr/bin/env python3
"""Build a COLMAP 4.2 scene with a bounded main map and all-view registration.

The expensive incremental map is initialized from motion/clarity keyframes.
Every remaining 8 FPS image is then registered to that model with COLMAP's
official ``image_registrator``.  COLMAP subsequently re-triangulates all tracks,
runs one global CUDA+cuDSS Ceres bundle adjustment, and exports the usual undistorted
Graphdeco/gsplat dataset.  No decoded image is deleted from the source stream.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sqlite3
import subprocess
import time
from itertools import combinations, pairwise
from pathlib import Path

from ooosplat_main_map import PROFILE as UPSTREAM_MAIN_PROFILE
from ooosplat_main_map import build as build_upstream_main_map
from sfm_feature_cache import matching_contract, reuse_database
from sfm_progress import sfm_phase

EXPECTED_PYCOLMAP_VERSION = "4.2.0"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-path", required=True, type=Path)
    parser.add_argument("--keyframe-manifest", required=True, type=Path)
    parser.add_argument(
        "--image-order-manifest",
        type=Path,
        help=(
            "Optional scene manifest whose database_image_order array defines "
            "the true video chronology for sequential matching"
        ),
    )
    parser.add_argument("--colmap", required=True, type=Path)
    parser.add_argument("--camera", default="OPENCV")
    parser.add_argument("--gpu-index", default="0")
    parser.add_argument("--sfm-max-image-size", type=int, default=-1)
    parser.add_argument("--sfm-max-features", type=int, default=8192)
    parser.add_argument("--mask-path", type=Path)
    parser.add_argument(
        "--matching-method", choices=("sequential-loop", "exhaustive"), default="sequential-loop"
    )
    parser.add_argument("--ba-gpu-index", default="0")
    parser.add_argument("--vocab-tree-path", required=True, type=Path)
    parser.add_argument("--sequential-overlap", type=int, default=30)
    parser.add_argument("--loop-detection-period", type=int, default=10)
    parser.add_argument("--loop-detection-num-images", type=int, default=50)
    parser.add_argument("--loop-detection-min-index-distance", type=int, default=30)
    parser.add_argument("--loop-detection-num-threads", type=int, default=8)
    parser.add_argument("--recovery-min-registration-ratio", type=float, default=0.5)
    parser.add_argument("--recovery-max-images", type=int, default=400)
    parser.add_argument("--main-map-max-images", type=int, default=400)
    parser.add_argument("--mapper-num-threads", type=int, default=-1)
    parser.add_argument("--main-map-profile", choices=(UPSTREAM_MAIN_PROFILE,))
    parser.add_argument("--main-map-input-kind", choices=("images", "video"), default="images")
    parser.add_argument("--prebuilt-main-map-receipt", type=Path,
                        help="Reuse this job's main map built before full sequential matching")
    parser.add_argument("--geometry-random-seed", type=int, default=-1)
    parser.add_argument("--ba-function-tolerance", type=float, default=1e-6)
    parser.add_argument("--tri-ignore-two-view-tracks", type=int, choices=(0, 1), default=1)
    parser.add_argument(
        "--prepared-database",
        type=Path,
        help="Snapshot this job's completed database; do not rerun extraction/matching",
    )
    parser.add_argument(
        "--raw-output-path",
        type=Path,
        help="Export raw sparse/0; let OOOSplat perform its own dataset normalization",
    )
    parser.add_argument("--reuse-database", type=Path)
    parser.add_argument("--reuse-cache-manifest", type=Path)
    return parser.parse_args()


def snapshot_prepared_database(source: Path, destination: Path, names: list[str]) -> dict:
    """Copy a consistent, read-only snapshot, including WAL, into a new run.

    This is ONLY for the same job's already-matched camera model and images.
    Cross-camera cache reuse must still use sfm_feature_cache's re-verification.
    """
    from contextlib import closing

    source = source.resolve(strict=True)
    if destination.exists() or source == destination.resolve():
        raise ValueError("prepared database destination must be new")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        stored_names = [row[0] for row in original.execute("SELECT name FROM images")]
        if len(names) != len(set(names)) or set(stored_names) != set(names):
            raise ValueError("prepared database image inventory does not match input")
        for table in ("keypoints", "descriptors"):
            if original.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != len(names):
                raise ValueError(f"prepared database lacks complete {table}")
        if not original.execute(
            "SELECT COUNT(*) FROM two_view_geometries WHERE rows > 0"
        ).fetchone()[0]:
            raise ValueError("prepared database has no verified matches")
        with closing(sqlite3.connect(destination)) as target:
            original.backup(target)
    return {
        "reused": True,
        "reason": "same-job-completed-database-snapshot",
        "source": str(source),
        "complete_matching_graph_reused": True,
        "raw_matches_reused": False,
        "calibration_unchanged": True,
    }


def database_pair_counts(database_path: Path) -> dict[str, int]:
    with sqlite3.connect(database_path) as database:
        return {
            "matched_pairs": int(database.execute("SELECT COUNT(*) FROM matches").fetchone()[0]),
            "verified_pairs": int(
                database.execute(
                    "SELECT COUNT(*) FROM two_view_geometries WHERE rows > 0"
                ).fetchone()[0]
            ),
        }


def run_command(command: list[str], label: str, timings: dict[str, float]) -> None:
    print(f"COLMAP 4.2 {label}: {' '.join(command)}", flush=True)
    started = time.perf_counter()
    from ooosplat_060_ba import run as run_with_upstream_ba
    run_with_upstream_ba(command)
    timings[f"{label}_seconds"] = time.perf_counter() - started


def model_stats(pycolmap, model_path: Path) -> dict[str, int]:
    reconstruction = pycolmap.Reconstruction(model_path)
    return {
        "registered_images": int(reconstruction.num_reg_images()),
        "points3D": int(reconstruction.num_points3D()),
    }


def temporal_coverage(pycolmap, model_path: Path, image_order: list[str]) -> dict[str, int]:
    """Summarize whether the selected component spans the full video."""
    reconstruction = pycolmap.Reconstruction(model_path)
    positions = {name: index for index, name in enumerate(image_order)}
    registered = sorted(
        positions[image.name] for image in reconstruction.images.values() if image.name in positions
    )
    if not registered:
        raise RuntimeError("reconstruction has no images from the ordered video stream")
    registered_set = set(registered)
    missing_runs: list[int] = []
    current_run = 0
    for index in range(len(image_order)):
        if index in registered_set:
            if current_run:
                missing_runs.append(current_run)
                current_run = 0
        else:
            current_run += 1
    if current_run:
        missing_runs.append(current_run)
    registered_gaps = [second - first for first, second in pairwise(registered)]
    return {
        "first_registered_index": registered[0],
        "last_registered_index": registered[-1],
        "leading_unregistered_images": registered[0],
        "trailing_unregistered_images": len(image_order) - 1 - registered[-1],
        "maximum_unregistered_run": max(missing_runs, default=0),
        "maximum_registered_index_gap": max(registered_gaps, default=0),
    }


def main() -> None:
    args = parse_args()
    source_path = args.source_path.resolve()
    image_path = source_path / "input"
    keyframe_manifest_path = args.keyframe_manifest.resolve()
    image_order_manifest_path = (
        args.image_order_manifest.resolve() if args.image_order_manifest is not None else None
    )
    colmap_path = args.colmap.resolve()
    vocab_tree_path = args.vocab_tree_path.resolve()
    distorted_path = source_path / "distorted"
    database_path = distorted_path / "database.db"
    if os.environ.get("OOOSPLAT_COLMAP_BACKEND") == "ooosplat-060":
        os.environ["OOOSPLAT_BA_DATABASE"] = str(database_path)
    main_mapper_path = distorted_path / "main_sparse"
    recovery_mapper_path = distorted_path / "recovery_sparse"
    registered_path = distorted_path / "registered"
    triangulated_path = distorted_path / "triangulated"
    global_ba_path = distorted_path / "global_ba"
    remaining_list_path = distorted_path / "remaining_images.txt"
    recovery_pairs_path = distorted_path / "recovery_keyframe_pairs.txt"

    required_paths = [image_path, keyframe_manifest_path, colmap_path]
    if args.prepared_database is None:
        required_paths.append(vocab_tree_path)
    else:
        required_paths.append(args.prepared_database)
    if image_order_manifest_path is not None:
        required_paths.append(image_order_manifest_path)
    for path in required_paths:
        if not path.exists():
            raise SystemExit(f"required input is unavailable: {path}")
    if any(
        path.exists()
        for path in (
            distorted_path,
            source_path / "images",
            source_path / "sparse",
        )
    ):
        raise SystemExit(f"refusing to overwrite an existing COLMAP run: {source_path}")
    if (
        args.sequential_overlap < 1
        or args.loop_detection_period < 1
        or args.loop_detection_num_images < 1
        or args.loop_detection_min_index_distance < 0
        or args.loop_detection_num_threads < 1
        or not 0.0 <= args.recovery_min_registration_ratio <= 1.0
        or args.recovery_max_images < 20
        or args.main_map_max_images < 20
        or args.mapper_num_threads == 0
        or args.mapper_num_threads < -1
        or not math.isfinite(args.ba_function_tolerance)
        or args.ba_function_tolerance < 0
    ):
        raise SystemExit("sequential matching options are invalid")
    if bool(args.reuse_database) != bool(args.reuse_cache_manifest):
        raise SystemExit("feature reuse requires both database and cache manifest")
    if args.prepared_database is not None and args.reuse_database is not None:
        raise SystemExit("same-job prepared database and cross-camera cache are exclusive")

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
    from ooosplat_060_ba import native_environment
    version = subprocess.check_output(
        [str(colmap_path), "version"], text=True, stderr=subprocess.STDOUT,
        env=native_environment(dict(os.environ)),
    )
    expected_cli = "4.2.1" if os.environ.get("OOOSPLAT_COLMAP_BACKEND") == "ooosplat-060" else "4.2.0"
    if f"COLMAP {expected_cli}" not in version:
        raise SystemExit(f"expected COLMAP {expected_cli} CLI, got: {version.strip()}")

    available_images = {
        path.name
        for path in image_path.iterdir()
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"}
    }
    if image_order_manifest_path is None:
        all_images = sorted(available_images)
    else:
        image_order_manifest = json.loads(image_order_manifest_path.read_text(encoding="utf-8"))
        all_images = [str(name) for name in image_order_manifest["database_image_order"]]
        if len(all_images) != len(set(all_images)):
            raise SystemExit("image-order manifest contains duplicate names")
        missing_ordered = sorted(set(all_images) - available_images)
        unordered = sorted(available_images - set(all_images))
        if missing_ordered or unordered:
            raise SystemExit(
                "image-order manifest does not match input images: "
                f"missing={missing_ordered[:5]}, unordered={unordered[:5]}"
            )
    keyframe_manifest = json.loads(keyframe_manifest_path.read_text(encoding="utf-8"))
    keyframes = [str(name) for name in keyframe_manifest["selected_files"]]
    all_image_set = set(all_images)
    if len(all_images) < 20 or len(keyframes) < 20:
        raise SystemExit("two-level SfM requires at least 20 input and keyframe images")
    if len(keyframes) > args.main_map_max_images:
        raise SystemExit(f"main map exceeds {args.main_map_max_images}-frame cap: {len(keyframes)}")
    if len(keyframes) != len(set(keyframes)):
        raise SystemExit("keyframe manifest contains duplicate names")
    unknown = sorted(set(keyframes) - all_image_set)
    if unknown:
        raise SystemExit(f"keyframe manifest references missing images: {unknown[:5]}")
    non_keyframes = [name for name in all_images if name not in set(keyframes)]

    distorted_path.mkdir(parents=True)
    main_mapper_path.mkdir()
    timings: dict[str, float] = {}
    started = time.perf_counter()

    reader_options = pycolmap.ImageReaderOptions()
    reader_options.camera_model = args.camera
    if args.mask_path is not None and args.mask_path.is_dir():
        reader_options.mask_path = args.mask_path
    extraction_options = pycolmap.FeatureExtractionOptions()
    extraction_options.use_gpu = True
    extraction_options.gpu_index = args.gpu_index
    extraction_options.max_image_size = args.sfm_max_image_size
    extraction_options.sift.max_num_features = args.sfm_max_features
    matching_options = pycolmap.FeatureMatchingOptions()
    matching_options.use_gpu = True
    matching_options.gpu_index = args.gpu_index
    matching_options.num_threads = args.loop_detection_num_threads
    verification_options = pycolmap.TwoViewGeometryOptions()
    verification_options.ransac.random_seed = args.geometry_random_seed
    pairing_options = pycolmap.SequentialPairingOptions()
    pairing_options.overlap = args.sequential_overlap
    pairing_options.quadratic_overlap = True
    pairing_options.loop_detection = True
    pairing_options.loop_detection_period = args.loop_detection_period
    pairing_options.loop_detection_num_images = args.loop_detection_num_images
    pairing_options.loop_detection_min_index_distance = args.loop_detection_min_index_distance
    pairing_options.num_threads = args.loop_detection_num_threads
    pairing_options.vocab_tree_path = vocab_tree_path
    if args.matching_method == "exhaustive":
        pairing_options = pycolmap.ExhaustivePairingOptions()
        pairing_options.block_size = 50
    # A completed same-job snapshot needs no vocabulary-tree indexing/hash or
    # cross-camera cache receipt. Recovery only uses explicit keyframe pairs.
    contract = (
        matching_contract(
            matching_options,
            method=args.matching_method,
            pairing=pairing_options,
            vocab_tree=vocab_tree_path if args.matching_method == "sequential-loop" else None,
        )
        if args.prepared_database is None
        else None
    )
    cache_report = {"reused": False, "reason": "no_cache_requested"}
    reuse_pairs_path = distorted_path / "reused_match_pairs.txt"
    sfm_phase("features", "Loading cached features for two-level SfM", 35, 37, len(all_images))
    stage_started = time.perf_counter()
    if args.prepared_database is not None:
        cache_report = snapshot_prepared_database(args.prepared_database, database_path, all_images)
        with pycolmap.Database.open(database_path) as prepared:
            if any(camera.model.name != args.camera for camera in prepared.read_all_cameras()):
                raise SystemExit("prepared database camera model does not match requested camera")
    elif args.reuse_database is not None:
        cache_report = reuse_database(
            pycolmap,
            source=args.reuse_database,
            receipt_path=args.reuse_cache_manifest,
            destination=database_path,
            image_path=image_path,
            names=all_images,
            camera_model=args.camera,
            extraction_options=extraction_options,
            contract=contract,
            pairs_path=reuse_pairs_path,
        )
    timings["feature_cache_import_seconds"] = time.perf_counter() - stage_started
    print("SfM feature cache: " + json.dumps(cache_report, ensure_ascii=False), flush=True)
    if not cache_report["reused"]:
        sfm_phase("features", "Extracting CUDA features for two-level SfM", 35, 37, len(all_images))
        print(
            f"COLMAP 4.2 CUDA feature extraction: camera={args.camera}, gpu_index={args.gpu_index}",
            flush=True,
        )
        stage_started = time.perf_counter()
        pycolmap.extract_features(
            database_path=database_path,
            image_path=image_path,
            image_names=all_images,
            camera_mode=pycolmap.CameraMode.SINGLE,
            reader_options=reader_options,
            extraction_options=extraction_options,
            device=pycolmap.Device.cuda,
        )
        timings["feature_extraction_seconds"] = time.perf_counter() - stage_started
    else:
        timings["feature_extraction_seconds"] = 0.0
    if cache_report.get("raw_matches_reused"):
        sfm_phase(
            "verification",
            f"Reverifying existing matches for the {args.camera} camera",
            37,
            45,
            cache_report["raw_match_pairs"],
        )
        stage_started = time.perf_counter()
        # COLMAP 4.2's dedicated verifier reads existing raw matches without
        # running SIFT again (verify_matches uses a feature-matching controller).
        verifier = pycolmap.GeometricVerifierOptions()
        verifier.num_threads = args.loop_detection_num_threads
        verifier.use_existing_relative_pose = False
        verifier.rig_verification = False
        pycolmap.geometric_verification(database_path, verifier_options=verifier)
        timings["reused_geometry_verification_seconds"] = time.perf_counter() - stage_started
    if not cache_report.get("complete_matching_graph_reused"):
        sfm_phase("matching", "Two-level SfM sequential matching and loop retrieval", 37, 50, len(all_images))
        print(
            "COLMAP 4.2 CUDA sequential matching with vocabulary-tree loop detection: "
            f"gpu_index={args.gpu_index}, overlap={args.sequential_overlap}",
            flush=True,
        )
        stage_started = time.perf_counter()
        matcher = (
            pycolmap.match_exhaustive
            if args.matching_method == "exhaustive"
            else pycolmap.match_sequential
        )
        matcher(
            database_path=database_path,
            matching_options=matching_options,
            verification_options=verification_options,
            pairing_options=pairing_options,
            device=pycolmap.Device.cuda,
        )
        timings["feature_matching_seconds"] = time.perf_counter() - stage_started
    else:
        timings["feature_matching_seconds"] = 0.0
        print(
            "Reused complete candidate graph; "
            "no repeated SIFT matching or vocabulary indexing",
            flush=True,
        )

    mapping_options = pycolmap.IncrementalPipelineOptions()
    mapping_options.image_names = keyframes
    mapping_options.ba_global_function_tolerance = args.ba_function_tolerance
    mapping_options.num_threads = args.mapper_num_threads
    mapping_options.triangulation.ignore_two_view_tracks = bool(args.tri_ignore_two_view_tracks)
    mapping_options.ba_use_gpu = os.environ.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060"
    mapping_options.ba_gpu_index = args.ba_gpu_index
    # Preserve the proven sequential/vocabulary-tree path for normal phone
    # captures: the first viable seed can be a tiny local component while a
    # later initialization reconstructs the dominant scene.  Keep multiple
    # models enabled, but cap the search so a fragmented capture cannot spend
    # unbounded time rebuilding every leftover component.  A still-low
    # registration ratio is handled by the bounded exhaustive recovery below.
    mapping_options.multiple_models = True
    mapping_options.max_num_models = 5
    print(
        f"COLMAP 4.2 main-map reconstruction: {len(keyframes)}/{len(all_images)} "
        f"motion/clarity keyframes, CUDA+cuDSS Ceres BA={args.ba_gpu_index}",
        flush=True,
    )
    stage_started = time.perf_counter()
    sfm_phase("main_map", "Reconstructing the main map for two-level SfM", 50, 65, len(keyframes))
    upstream_main_audit = None
    if args.prebuilt_main_map_receipt is not None:
        if not args.main_map_profile or args.prepared_database is None or not args.raw_output_path:
            raise SystemExit("prebuilt main map requires this OOOSplat job's prepared database")
        from ooosplat_main_first import reuse as reuse_prebuilt_main_map
        reconstructions, upstream_main_audit = reuse_prebuilt_main_map(
            pycolmap, args.prebuilt_main_map_receipt, args.prepared_database,
            image_path, keyframes, main_mapper_path, timings,
        )
    elif args.main_map_profile:
        if args.prepared_database is None or not args.raw_output_path:
            raise SystemExit("upstream main-map profile requires this OOOSplat job's database")
        reconstructions, upstream_main_audit = build_upstream_main_map(
            pycolmap, colmap_path, database_path, image_path, main_mapper_path,
            keyframes, args.main_map_input_kind, args.tri_ignore_two_view_tracks, timings,
        )
    else:
        reconstructions = pycolmap.incremental_mapping(
            database_path=database_path,
            image_path=image_path,
            output_path=main_mapper_path,
            options=mapping_options,
        )
        timings["main_mapping_seconds"] = time.perf_counter() - stage_started
    if not reconstructions:
        raise SystemExit("keyframe main-map reconstruction produced no model")
    selected_model_id = max(
        reconstructions,
        key=lambda model_id: (
            reconstructions[model_id].num_reg_images(),
            reconstructions[model_id].num_points3D(),
            -int(model_id),
        ),
    )
    main_model_path = main_mapper_path / str(selected_model_id)
    main_stats = model_stats(pycolmap, main_model_path)
    print(f"Selected keyframe model {selected_model_id}: {main_stats}", flush=True)
    selected_model_source = (
        "ooosplat-upstream-main-map" if args.main_map_profile else "sequential-vocab-tree-loop"
    )
    registration_recovery: dict[str, object] = {
        "attempted": False,
        "trigger_ratio": args.recovery_min_registration_ratio,
        "max_images": args.recovery_max_images,
        "initial_registered_images": main_stats["registered_images"],
        "initial_registration_ratio": main_stats["registered_images"] / len(keyframes),
    }

    # Sequential matching is the efficient production path, but very short or
    # fast phone captures can still fragment into a tiny component.  Only for
    # that catastrophic case, complete the missing match graph on the already
    # extracted CUDA SIFT features and rebuild the bounded keyframe map.  This
    # leaves successful long-scene jobs untouched and avoids training a small,
    # misleading fragment merely because one mapper seed won the first pass.
    if (
        not args.main_map_profile
        and main_stats["registered_images"] / len(keyframes) < args.recovery_min_registration_ratio
        and len(keyframes) <= args.recovery_max_images
    ):
        print(
            "Low keyframe registration ratio; running bounded CUDA exhaustive "
            f"recovery for {len(keyframes)} images",
            flush=True,
        )
        recovery_pairs_path.write_text(
            "".join(f"{first} {second}\n" for first, second in combinations(keyframes, 2)),
            encoding="utf-8",
        )
        recovery_pairing_options = pycolmap.ImportedPairingOptions()
        recovery_pairing_options.match_list_path = recovery_pairs_path
        sfm_phase(
            "pair_matching",
            "Matching additional pairs within the main-map budget",
            65,
            68,
            len(keyframes) * (len(keyframes) - 1) // 2,
        )
        stage_started = time.perf_counter()
        pycolmap.match_image_pairs(
            database_path=database_path,
            matching_options=matching_options,
            verification_options=verification_options,
            pairing_options=recovery_pairing_options,
            device=pycolmap.Device.cuda,
        )
        timings["recovery_feature_matching_seconds"] = time.perf_counter() - stage_started
        recovery_mapper_path.mkdir()
        recovery_mapping_options = pycolmap.IncrementalPipelineOptions()
        recovery_mapping_options.image_names = keyframes
        recovery_mapping_options.ba_global_function_tolerance = args.ba_function_tolerance
        recovery_mapping_options.num_threads = args.mapper_num_threads
        recovery_mapping_options.triangulation.ignore_two_view_tracks = bool(
            args.tri_ignore_two_view_tracks
        )
        recovery_mapping_options.ba_use_gpu = os.environ.get("OOOSPLAT_COLMAP_BACKEND") != "ooosplat-060"
        recovery_mapping_options.ba_gpu_index = args.ba_gpu_index
        # Keep several initializations so a tiny first seed cannot hide the
        # dominant component, but cap the default 50-model search.  Building
        # every leftover fragment only repeats local BA and caused the long
        # runtime tail on failed phone captures.
        recovery_mapping_options.multiple_models = True
        recovery_mapping_options.max_num_models = 5
        stage_started = time.perf_counter()
        sfm_phase("main_map", "Retrying reconstruction within the main-map budget", 68, 72, len(keyframes))
        recovery_reconstructions = pycolmap.incremental_mapping(
            database_path=database_path,
            image_path=image_path,
            output_path=recovery_mapper_path,
            options=recovery_mapping_options,
        )
        timings["recovery_mapping_seconds"] = time.perf_counter() - stage_started
        registration_recovery["attempted"] = True
        registration_recovery["requested_pairs"] = len(keyframes) * (len(keyframes) - 1) // 2
        if recovery_reconstructions:
            recovery_model_id = max(
                recovery_reconstructions,
                key=lambda model_id: (
                    recovery_reconstructions[model_id].num_reg_images(),
                    recovery_reconstructions[model_id].num_points3D(),
                    -int(model_id),
                ),
            )
            recovery_model_path = recovery_mapper_path / str(recovery_model_id)
            recovery_stats = model_stats(pycolmap, recovery_model_path)
            registration_recovery.update(
                {
                    "selected_model_id": int(recovery_model_id),
                    "registered_images": recovery_stats["registered_images"],
                    "points3D": recovery_stats["points3D"],
                    "registration_ratio": recovery_stats["registered_images"] / len(keyframes),
                }
            )
            if (
                recovery_stats["registered_images"],
                recovery_stats["points3D"],
            ) > (main_stats["registered_images"], main_stats["points3D"]):
                selected_model_id = recovery_model_id
                main_model_path = recovery_model_path
                main_stats = recovery_stats
                selected_model_source = "bounded-cuda-exhaustive-recovery"
        else:
            registration_recovery["error"] = "recovery_mapper_produced_no_model"

    main_reconstruction = pycolmap.Reconstruction(main_model_path)
    main_registered_names = {image.name for image in main_reconstruction.images.values()}
    registration_candidates = [name for name in all_images if name not in main_registered_names]
    remaining_list_path.write_text("\n".join(registration_candidates) + "\n", encoding="utf-8")

    registered_path.mkdir()
    sfm_phase(
        "registration",
        "Registering the remaining real frames for two-level SfM",
        72,
        78,
        len(all_images),
        len(main_registered_names),
    )
    if registration_candidates:
        run_command(
            [
                str(colmap_path),
                "image_registrator",
                "--database_path",
                str(database_path),
                "--input_path",
                str(main_model_path),
                "--output_path",
                str(registered_path),
                "--Mapper.image_list_path",
                str(remaining_list_path),
                "--Mapper.multiple_models",
                "0",
                "--Mapper.fix_existing_frames",
                "1",
                "--Mapper.ba_use_gpu",
                "1",
                "--Mapper.ba_gpu_index",
                args.ba_gpu_index,
                "--Mapper.ba_global_function_tolerance",
                str(args.ba_function_tolerance),
                "--Mapper.num_threads",
                str(args.mapper_num_threads),
            ],
            "remaining_registration",
            timings,
        )
    else:
        for path in main_model_path.iterdir():
            shutil.copy2(path, registered_path / path.name)
        timings["remaining_registration_seconds"] = 0.0
    registration_stats = model_stats(pycolmap, registered_path)

    triangulated_path.mkdir()
    sfm_phase(
        "triangulation", "Triangulating all registered views for two-level SfM", 78, 80, registration_stats["registered_images"]
    )
    run_command(
        [
            str(colmap_path),
            "point_triangulator",
            "--database_path",
            str(database_path),
            "--image_path",
            str(image_path),
            "--input_path",
            str(registered_path),
            "--output_path",
            str(triangulated_path),
            "--clear_points",
            "1",
            "--refine_intrinsics",
            "0",
            "--Mapper.ba_use_gpu",
            "1",
            "--Mapper.ba_gpu_index",
            args.ba_gpu_index,
            "--Mapper.num_threads",
            str(args.mapper_num_threads),
            "--Mapper.ba_global_function_tolerance",
            str(args.ba_function_tolerance),
            "--Mapper.tri_ignore_two_view_tracks",
            str(args.tri_ignore_two_view_tracks),
        ],
        "all_view_triangulation",
        timings,
    )
    triangulation_stats = model_stats(pycolmap, triangulated_path)

    global_ba_path.mkdir()
    sfm_phase(
        "bundle_adjustment",
        "Two-level SfM global GPU bundle adjustment",
        80,
        83,
        triangulation_stats["registered_images"],
    )
    run_command(
        [
            str(colmap_path),
            "bundle_adjuster",
            "--input_path",
            str(triangulated_path),
            "--output_path",
            str(global_ba_path),
            "--BundleAdjustment.backend",
            "CERES",
            "--BundleAdjustmentCeres.use_gpu",
            "1",
            "--BundleAdjustmentCeres.gpu_index",
            args.ba_gpu_index,
            "--BundleAdjustmentCeres.function_tolerance",
            str(args.ba_function_tolerance),
        ],
        "global_bundle_adjustment",
        timings,
    )
    final_stats = model_stats(pycolmap, global_ba_path)
    final_temporal_coverage = temporal_coverage(pycolmap, global_ba_path, all_images)
    if final_stats["registered_images"] < main_stats["registered_images"]:
        raise SystemExit("remaining-frame registration lost main-map cameras")

    if args.raw_output_path is not None:
        sparse_path = args.raw_output_path.resolve()
        sparse_path.mkdir(exist_ok=True)
        if any(sparse_path.iterdir()):
            raise SystemExit("refusing to overwrite raw sparse output")
        normalized_model_path = sparse_path / "0"
        normalized_model_path.mkdir()
        for item in global_ba_path.iterdir():
            if item.is_file():
                shutil.copy2(item, normalized_model_path / item.name)
        timings["image_undistortion_seconds"] = 0.0
    else:
        print("COLMAP 4.2 image undistortion", flush=True)
        sfm_phase("undistortion", "Undistorting images for two-level SfM", 83, 85, final_stats["registered_images"])
        stage_started = time.perf_counter()
        pycolmap.undistort_images(
            output_path=source_path,
            input_path=global_ba_path,
            image_path=image_path,
            output_type="COLMAP",
        )
        timings["image_undistortion_seconds"] = time.perf_counter() - stage_started
        sparse_path = source_path / "sparse"
        normalized_model_path = sparse_path / "0"
        normalized_model_path.mkdir(exist_ok=True)
        for item in list(sparse_path.iterdir()):
            if item.name != "0":
                shutil.move(str(item), normalized_model_path / item.name)
    for required in ("cameras.bin", "images.bin", "points3D.bin"):
        if not (normalized_model_path / required).is_file():
            raise SystemExit(f"undistorted model is missing {required}")

    timings["total_seconds"] = time.perf_counter() - started
    manifest = {
        "schema_version": 1,
        "method": "two-level-keyframe-map-official-register-triangulate-global-ba",
        "pycolmap_version": pycolmap.__version__,
        "pycolmap_cuda": bool(pycolmap.has_cuda),
        "input_images": len(all_images),
        "main_map_requested_images": len(keyframes),
        "main_map_max_images": args.main_map_max_images,
        "ba_function_tolerance": args.ba_function_tolerance,
        "prepared_database_snapshot": args.prepared_database is not None,
        "output_dataset_normalizer": "ooosplat" if args.raw_output_path else "pycolmap",
        "non_keyframe_images": len(non_keyframes),
        "remaining_requested_images": len(registration_candidates),
        "keyframe_manifest": str(keyframe_manifest_path),
        "image_order_manifest": (
            str(image_order_manifest_path) if image_order_manifest_path is not None else None
        ),
        "feature_extraction": {
            "device": "cuda",
            "gpu_index": args.gpu_index,
            "camera_mode": "SINGLE",
            "camera_model": args.camera,
        },
        "feature_cache": cache_report,
        "feature_matching": {
            "device": "cuda",
            "gpu_index": args.gpu_index,
            "method": "sequential-vocab-tree-loop",
            "sequential_overlap": args.sequential_overlap,
            "quadratic_overlap": True,
            "loop_detection": True,
            "loop_detection_period": args.loop_detection_period,
            "loop_detection_num_images": args.loop_detection_num_images,
            "loop_detection_min_index_distance": (args.loop_detection_min_index_distance),
            "loop_detection_num_threads": args.loop_detection_num_threads,
            "vocab_tree_path": str(vocab_tree_path),
            **database_pair_counts(database_path),
        },
        "main_map": {
            "selected_model_id": int(selected_model_id),
            "selected_model_source": selected_model_source,
            **main_stats,
            "upstream_audit": upstream_main_audit,
        },
        "registration_recovery": registration_recovery,
        "registration": registration_stats,
        "triangulation": triangulation_stats,
        "global_bundle_adjustment": {
            "backend": "CERES",
            "use_gpu": True,
            "gpu_sparse_solver": "cuDSS",
            "cpu_fallback_allowed": False,
            "gpu_index": args.ba_gpu_index,
            **final_stats,
        },
        "registration_ratio": final_stats["registered_images"] / len(all_images),
        "temporal_coverage": final_temporal_coverage,
        "timings": timings,
    }
    manifest_path = source_path / "colmap42_two_level_manifest.json"
    if args.prepared_database is not None:
        # Record the official runtime fallback accurately, not an unverified
        # guarantee copied from Stage5's build-time solver audit.
        manifest["global_bundle_adjustment"]["cpu_fallback_allowed"] = True
        manifest["feature_matching"]["method"] = "same-job-prepared-database"
    if args.prebuilt_main_map_receipt is not None:
        manifest["feature_matching"] = {
            "device": "cuda", "gpu_index": args.gpu_index,
            "method": "exhaustive-main-map-then-full-sequential-loop",
            "effective_sequential_arguments": json.loads(
                args.prebuilt_main_map_receipt.read_text())["sequential_arguments"],
            **database_pair_counts(database_path),
        }
        manifest["prebuilt_main_map_receipt"] = str(args.prebuilt_main_map_receipt)
    if os.environ.get("OOOSPLAT_COLMAP_BACKEND") == "ooosplat-060":
        ba_audit = json.loads((database_path.parent / "splatcapture-ba-060.json").read_text())
        final_ba = next(item for item in reversed(ba_audit) if item["command"] == "bundle_adjuster")
        caspar = final_ba["selection"]["gpu_index"] is not None and not final_ba["retried_ceres"]
        manifest["global_bundle_adjustment"].update(
            backend="CASPAR" if caspar else "CERES", use_gpu=caspar,
            gpu_sparse_solver="Caspar" if caspar else None,
            cpu_fallback_allowed=True, upstream_060_audit=final_ba,
        )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
