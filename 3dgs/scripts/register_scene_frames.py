#!/usr/bin/env python3
"""Register additional real frames from a WorldMirror camera seed.

WorldMirror's exported COLMAP model contains camera intrinsics/extrinsics but no
feature tracks.  This adapter extracts and matches CUDA SIFT features, first
triangulates tracks with the WorldMirror cameras held fixed, and then lets the
COLMAP incremental mapper register only the remaining real video frames.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pycolmap
from remap_worldmirror_seed import remap_seed_to_database
from sfm_feature_cache import matching_contract, record_features, record_matching
from sfm_progress import sfm_phase

EXPECTED_PYCOLMAP_VERSION = "4.2.0"
MAX_IMAGE_ID = 2_147_483_647
INDEPENDENT_SFM_FALLBACK_EXIT_CODE = 42


def _require_new(path: Path, label: str) -> None:
    if path.exists():
        raise SystemExit(f"refusing to overwrite existing {label}: {path}")


def _registered_names(reconstruction: pycolmap.Reconstruction) -> set[str]:
    return {
        reconstruction.image(image_id).name
        for image_id in reconstruction.reg_image_ids()
    }


def _verified_image_ids(database_path: Path) -> set[int]:
    """Return image IDs incident to at least one verified correspondence edge."""
    connected: set[int] = set()
    with sqlite3.connect(database_path) as database:
        for (pair_id,) in database.execute(
            "SELECT pair_id FROM two_view_geometries WHERE rows > 0"
        ):
            image_id2 = int(pair_id) % MAX_IMAGE_ID
            image_id1 = (int(pair_id) - image_id2) // MAX_IMAGE_ID
            connected.update((image_id1, image_id2))
    return connected


def _deregister_seed_frames(
    reconstruction: pycolmap.Reconstruction, image_names: set[str]
) -> list[str]:
    removed: list[str] = []
    for image_id in list(reconstruction.reg_image_ids()):
        image = reconstruction.image(image_id)
        if image.name not in image_names:
            continue
        removed.append(image.name)
        reconstruction.deregister_frame(image.frame_id)
    return sorted(removed)


def _zero_track_seed_names(
    reconstruction: pycolmap.Reconstruction, seed_names: set[str]
) -> set[str]:
    return {
        reconstruction.image(image_id).name
        for image_id in reconstruction.reg_image_ids()
        if reconstruction.image(image_id).name in seed_names
        and not reconstruction.image(image_id).get_observation_point2D_idxs()
    }


def _run_command(command: list[str], label: str, timings: dict[str, float]) -> None:
    print(f"COLMAP 4.2 {label}: {' '.join(command)}", flush=True)
    started = time.perf_counter()
    subprocess.run(command, check=True)
    timings[f"{label}_seconds"] = time.perf_counter() - started


def _request_independent_sfm_fallback(
    work_dir: Path,
    *,
    reason: str,
    input_images: int,
    seed_images: int,
    active_seed_names: set[str],
    skipped_seed_names: list[str],
    disconnected_seed_names: set[str],
    zero_track_seed_names: set[str],
    timings: dict[str, float],
    total_started: float,
    details: dict[str, object] | None = None,
) -> None:
    """Write a machine-readable hand-off instead of forcing a weak seed map."""
    payload: dict[str, object] = {
        "schema_version": 1,
        "status": "independent_sfm_required",
        "reason": reason,
        "exit_code": INDEPENDENT_SFM_FALLBACK_EXIT_CODE,
        "input_images": input_images,
        "worldmirror_seed_images": seed_images,
        "active_worldmirror_seed_images": len(active_seed_names),
        "active_worldmirror_seed_ratio": len(active_seed_names) / seed_images,
        "skipped_worldmirror_seed_images": len(skipped_seed_names),
        "skipped_worldmirror_seed_names": skipped_seed_names,
        "disconnected_worldmirror_seed_names": sorted(disconnected_seed_names),
        "zero_track_worldmirror_seed_names": sorted(zero_track_seed_names),
        "timings": {
            **timings,
            "total_seconds": time.perf_counter() - total_started,
        },
    }
    if details:
        payload.update(details)
    output_path = work_dir / "fallback_request.json"
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), flush=True)
    raise SystemExit(INDEPENDENT_SFM_FALLBACK_EXIT_CODE)


def _check_registered_extra_frames(
    work_dir: Path,
    *,
    image_names: set[str],
    seed_names: set[str],
    registered_names: set[str],
    minimum: int,
    active_seed_names: set[str],
    skipped_seed_names: list[str],
    disconnected_seed_names: set[str],
    zero_track_seed_names: set[str],
    timings: dict[str, float],
    total_started: float,
) -> list[str]:
    """Hand an insufficient extension to existing SfM recovery, not a hard exit.

    A small input may consist entirely of WorldMirror seeds. Never require more
    additional images than the input actually contains; do not invent duplicates
    or lower the configured requirement for larger inputs.
    """
    if minimum < 0:
        raise ValueError("minimum additional registration must be nonnegative")
    available = len(image_names - seed_names)
    required = min(minimum, available)
    extra_registered = sorted(registered_names - seed_names)
    if len(extra_registered) < required:
        _request_independent_sfm_fallback(
            work_dir,
            reason="insufficient_additional_real_frame_registration",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=skipped_seed_names,
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=zero_track_seed_names,
            timings=timings,
            total_started=total_started,
            details={
                "registered_images": len(registered_names),
                "additional_registered_images": len(extra_registered),
                "available_additional_images": available,
                "configured_min_extra_registered": minimum,
                "required_extra_registered": required,
            },
        )
    return extra_registered


def _fixed_seed_bundle_adjustment(
    reconstruction: pycolmap.Reconstruction,
    fixed_seed_names: set[str],
    gpu_index: str,
) -> pycolmap.BundleAdjustmentSummary:
    config = pycolmap.BundleAdjustmentConfig()
    fixed_frames: set[int] = set()
    fixed_cameras: set[int] = set()
    for image_id in reconstruction.reg_image_ids():
        image = reconstruction.image(image_id)
        config.add_image(image_id)
        if image.name in fixed_seed_names:
            fixed_frames.add(image.frame_id)
            fixed_cameras.add(image.camera_id)
    if len(fixed_frames) < 2:
        raise RuntimeError(
            "at least two connected WorldMirror seed poses are required for fixed BA"
        )
    for frame_id in fixed_frames:
        config.set_constant_rig_from_world_pose(frame_id)
    for camera_id in fixed_cameras:
        config.set_constant_cam_intrinsics(camera_id)

    options = pycolmap.BundleAdjustmentOptions()
    options.refine_principal_point = False
    # Every phone image is represented by a trivial one-camera rig. Its
    # sensor-from-rig transform must stay identity; non-seed rig-from-world
    # poses remain variable while WorldMirror seed poses are fixed above.
    options.refine_sensor_from_rig = False
    options.ceres.use_gpu = True
    options.ceres.gpu_index = gpu_index
    options.ceres.solver_options.function_tolerance = 1e-6
    options.ceres.solver_options.num_threads = 8
    adjuster = pycolmap.create_default_bundle_adjuster(
        options, config, reconstruction
    )
    return adjuster.solve()


def _mapping_options(
    *,
    image_names: list[str],
    constant_cameras: set[int],
    gpu_index: str,
) -> pycolmap.IncrementalPipelineOptions:
    options = pycolmap.IncrementalPipelineOptions()
    options.image_names = image_names
    options.multiple_models = False
    options.num_threads = 8
    options.min_model_size = 2
    options.fix_existing_frames = True
    options.mapper.fix_existing_frames = True
    options.constant_cameras = constant_cameras
    options.mapper.constant_cameras = constant_cameras
    options.ba_refine_principal_point = False
    options.ba_use_gpu = True
    options.ba_gpu_index = gpu_index
    return options


def main() -> None:
    # Load pycolmap's pinned OpenSSL first. The base Python _hashlib has a
    # different libcrypto RPATH; importing it first breaks this A100 toolchain.
    import hashlib

    parser = argparse.ArgumentParser(
        description="Seed COLMAP 4.2 with WorldMirror cameras and add real frames"
    )
    parser.add_argument("--image-path", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--worldmirror-sparse", type=Path, required=True)
    parser.add_argument("--worldmirror-gaussians", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--keyframe-manifest", type=Path, required=True)
    parser.add_argument("--colmap", type=Path, required=True)
    parser.add_argument("--main-map-max-images", type=int, default=400)
    parser.add_argument("--main-map-min-registration-ratio", type=float, default=0.5)
    parser.add_argument("--min-active-seed-ratio", type=float, default=0.5)
    parser.add_argument("--gpu-index", default="0")
    parser.add_argument("--sfm-max-image-size", type=int, default=-1)
    parser.add_argument("--sfm-max-features", type=int, default=8192)
    parser.add_argument("--mask-path", type=Path)
    parser.add_argument("--ba-gpu-index")
    parser.add_argument("--phase", choices=("all", "features", "matching", "mapping"), default="all")
    parser.add_argument("--min-extra-registered", type=int, default=8)
    parser.add_argument(
        "--matching-method",
        choices=("exhaustive", "sequential-loop"),
        default="exhaustive",
    )
    parser.add_argument("--vocab-tree-path", type=Path)
    parser.add_argument("--sequential-overlap", type=int, default=30)
    parser.add_argument("--loop-detection-period", type=int, default=10)
    parser.add_argument("--loop-detection-num-images", type=int, default=50)
    parser.add_argument("--loop-detection-min-index-distance", type=int, default=30)
    parser.add_argument("--loop-detection-num-threads", type=int, default=8)
    args = parser.parse_args()
    ba_gpu_index = args.ba_gpu_index or args.gpu_index.split(",")[0]

    image_path = args.image_path.resolve()
    manifest_path = args.manifest.resolve()
    seed_path = args.worldmirror_sparse.resolve()
    gaussian_path = args.worldmirror_gaussians.resolve()
    work_dir = args.work_dir.resolve()
    dataset_dir = args.dataset_dir.resolve()
    keyframe_manifest_path = args.keyframe_manifest.resolve()
    colmap_path = args.colmap.resolve()
    vocab_tree_path = (
        args.vocab_tree_path.resolve() if args.vocab_tree_path is not None else None
    )

    if pycolmap.__version__ != EXPECTED_PYCOLMAP_VERSION or not pycolmap.has_cuda:
        raise SystemExit(
            f"CUDA PyCOLMAP {EXPECTED_PYCOLMAP_VERSION} is required; "
            f"got version={pycolmap.__version__}, cuda={pycolmap.has_cuda}"
        )
    for path, label in (
        (image_path, "image directory"),
        (manifest_path, "frame manifest"),
        (seed_path, "WorldMirror sparse model"),
        (gaussian_path, "WorldMirror Gaussian PLY"),
        (keyframe_manifest_path, "SfM keyframe manifest"),
        (colmap_path, "COLMAP 4.2 executable"),
    ):
        if args.phase == "features" and path in (seed_path, gaussian_path):
            continue
        if not path.exists():
            raise SystemExit(f"missing {label}: {path}")
    if args.phase in ("all", "features"):
        _require_new(work_dir, "registration work directory")
    elif not (work_dir / "phase.json").is_file():
        raise SystemExit("previous SfM phase has not committed its manifest")
    _require_new(dataset_dir, "output dataset")
    if args.main_map_max_images < 20:
        raise SystemExit("main-map frame cap must be at least 20")
    if not 0.0 <= args.main_map_min_registration_ratio <= 1.0:
        raise SystemExit("main-map registration ratio must be between zero and one")
    if not 0.0 <= args.min_active_seed_ratio <= 1.0:
        raise SystemExit("active-seed ratio must be between zero and one")
    if args.min_extra_registered < 0:
        raise SystemExit("minimum additional registration must be nonnegative")
    if args.matching_method == "sequential-loop":
        if vocab_tree_path is None or not vocab_tree_path.is_file():
            raise SystemExit("sequential-loop matching requires a vocabulary tree")
        if (
            args.sequential_overlap < 1
            or args.loop_detection_period < 1
            or args.loop_detection_num_images < 1
            or args.loop_detection_min_index_distance < 0
            or args.loop_detection_num_threads < 1
        ):
            raise SystemExit("sequential-loop matching options are invalid")
    work_dir.mkdir(parents=True, exist_ok=args.phase in ("matching", "mapping"))
    timings: dict[str, float] = {}
    total_started = time.perf_counter()
    phase_signature = {
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "keyframes_sha256": hashlib.sha256(keyframe_manifest_path.read_bytes()).hexdigest(),
        "image_path": str(image_path),
    }
    if args.phase in ("matching", "mapping"):
        previous = json.loads((work_dir / "phase.json").read_text())
        expected = "features" if args.phase == "matching" else "matching"
        if previous["phase"] != expected or previous["signature"] != phase_signature:
            raise SystemExit("SfM phase inputs changed or predecessor is not complete")
        timings.update(previous["timings"])
        total_started -= sum(timings.values())

    def commit_phase(phase):
        temporary = work_dir / "phase.json.tmp"
        temporary.write_text(json.dumps({"phase": phase, "signature": phase_signature,
                                         "timings": timings}, indent=2))
        temporary.replace(work_dir / "phase.json")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    image_names = [str(name) for name in manifest["database_image_order"]]
    seed_entries = manifest["worldmirror_frames"]
    seed_name_order = [str(entry["name"]) for entry in seed_entries]
    seed_names = set(seed_name_order)
    keyframe_manifest = json.loads(
        keyframe_manifest_path.read_text(encoding="utf-8")
    )
    requested_keyframes = [
        str(name) for name in keyframe_manifest["selected_files"]
    ]
    if len(image_names) != len(set(image_names)):
        raise SystemExit("frame manifest contains duplicate image names")
    if len(requested_keyframes) != len(set(requested_keyframes)):
        raise SystemExit("SfM keyframe manifest contains duplicate image names")
    unknown_keyframes = sorted(set(requested_keyframes) - set(image_names))
    if unknown_keyframes:
        raise SystemExit(
            f"SfM keyframe manifest references unknown images: {unknown_keyframes[:5]}"
        )
    missing_images = [name for name in image_names if not (image_path / name).is_file()]
    if missing_images:
        raise SystemExit(f"frame images are missing: {missing_images[:5]}")

    database_path = work_dir / "database.db"
    feature_options = pycolmap.FeatureExtractionOptions()
    feature_options.use_gpu = True
    feature_options.gpu_index = args.gpu_index
    feature_options.max_image_size = args.sfm_max_image_size
    feature_options.sift.max_num_features = args.sfm_max_features
    reader_options = pycolmap.ImageReaderOptions()
    reader_options.camera_model = "SIMPLE_PINHOLE"
    if args.mask_path is not None and args.mask_path.is_dir():
        reader_options.mask_path = args.mask_path
    stage_started = time.perf_counter()
    if args.phase in ("all", "features"):
        sfm_phase("features", "CUDA SIFT feature extraction", 0, 5, len(image_names))
        pycolmap.extract_features(
            database_path,
            image_path,
            image_names=image_names,
            camera_mode=pycolmap.CameraMode.PER_IMAGE,
            reader_options=reader_options,
            extraction_options=feature_options,
            device=pycolmap.Device.cuda,
        )
        timings["feature_extraction_seconds"] = time.perf_counter() - stage_started
        record_features(work_dir / "feature-cache.json", image_path, image_names,
                        feature_options, pycolmap.__version__)
    if args.phase == "features":
        commit_phase("features")
        return

    seed = pycolmap.Reconstruction(str(seed_path))
    if seed.num_reg_images() != len(seed_names):
        raise SystemExit(
            "WorldMirror camera count differs from selected frame count: "
            f"{seed.num_reg_images()} != {len(seed_names)}"
        )
    seed_images = [seed.image(image_id) for image_id in sorted(seed.reg_image_ids())]
    exported_seed_names = [image.name for image in seed_images]
    if set(exported_seed_names) != seed_names:
        # The official WorldMirror exporter deliberately writes generic COLMAP
        # names (image_0001.jpg, ...), even when the selected input files retain
        # their video frame indices.  Image IDs preserve the inference order, so
        # map that order back to the manifest before transcribing database IDs.
        for image, manifest_name in zip(seed_images, seed_name_order, strict=True):
            image.name = manifest_name
    if _registered_names(seed) != seed_names:
        raise SystemExit("could not map WorldMirror cameras to selected frame names")

    with pycolmap.Database.open(database_path) as database:
        pixel_mappings = None
        if manifest.get("pixel_coordinate_policy") == "explicit-worldmirror-to-dense-affine":
            pixel_mappings = {entry["name"]: entry["worldmirror_to_dense"] for entry in seed_entries}
        seed = remap_seed_to_database(seed, database, pixel_mappings)
        for image_id in seed.reg_image_ids():
            image = seed.image(image_id)
            database_image = database.read_image_with_name(image.name)
            if database_image.image_id != image.image_id:
                raise SystemExit(
                    f"database remapping failed for {image.name}: "
                    f"{database_image.image_id} != {image.image_id}"
                )
            if database_image.camera_id != image.camera_id:
                raise SystemExit(
                    f"camera remapping failed for {image.name}: "
                    f"{database_image.camera_id} != {image.camera_id}"
                )
            database.update_camera(seed.camera(image.camera_id))

    remapped_seed_path = work_dir / "seed"
    remapped_seed_path.mkdir(exist_ok=args.phase == "mapping")
    seed.write(str(remapped_seed_path))

    matching_options = pycolmap.FeatureMatchingOptions()
    matching_options.use_gpu = True
    matching_options.gpu_index = args.gpu_index
    stage_started = time.perf_counter()
    if args.phase != "mapping":
        sfm_phase("matching", "Sequential matching and loop retrieval along the WorldMirror seed path", 5, 20, len(image_names))
    if args.matching_method == "exhaustive":
        pairing_options = pycolmap.ExhaustivePairingOptions()
        pairing_options.block_size = 50
        if args.phase != "mapping":
            pycolmap.match_exhaustive(
                database_path,
                matching_options=matching_options,
                pairing_options=pairing_options,
                device=pycolmap.Device.cuda,
            )
        matching_report: dict[str, object] = {"method": "exhaustive-cuda"}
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
        if args.phase != "mapping":
            pycolmap.match_sequential(
                database_path,
                matching_options=matching_options,
                pairing_options=pairing_options,
                device=pycolmap.Device.cuda,
            )
        matching_report = {
            "method": "sequential-vocab-tree-loop",
            "sequential_overlap": args.sequential_overlap,
            "quadratic_overlap": True,
            "loop_detection_period": args.loop_detection_period,
            "loop_detection_num_images": args.loop_detection_num_images,
            "loop_detection_min_index_distance": (
                args.loop_detection_min_index_distance
            ),
            "loop_detection_num_threads": args.loop_detection_num_threads,
            "vocab_tree_path": str(vocab_tree_path),
        }
    if args.phase != "mapping":
        timings["feature_matching_seconds"] = time.perf_counter() - stage_started
        record_matching(work_dir / "feature-cache.json", matching_contract(
            matching_options, method=args.matching_method, pairing=pairing_options,
            vocab_tree=vocab_tree_path if args.matching_method == "sequential-loop" else None,
        ))
    with sqlite3.connect(database_path) as database:
        matching_report["matched_pairs"] = int(
            database.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        )
        matching_report["verified_pairs"] = int(
            database.execute(
                "SELECT COUNT(*) FROM two_view_geometries WHERE rows > 0"
            ).fetchone()[0]
        )

    if args.phase == "matching":
        (work_dir / "matching.json").write_text(json.dumps(matching_report, indent=2))
        commit_phase("matching")
        return
    if args.phase == "mapping":
        matching_report = json.loads((work_dir / "matching.json").read_text())

    verified_image_ids = _verified_image_ids(database_path)
    disconnected_seed_names = {
        seed.image(image_id).name
        for image_id in seed.reg_image_ids()
        if image_id not in verified_image_ids
    }
    _deregister_seed_frames(seed, disconnected_seed_names)
    active_seed_names = _registered_names(seed)
    if len(active_seed_names) < 2:
        _request_independent_sfm_fallback(
            work_dir,
            reason="too_few_worldmirror_seeds_with_verified_feature_edges",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=sorted(seed_names - active_seed_names),
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=set(),
            timings=timings,
            total_started=total_started,
        )
    constant_cameras = {
        seed.image(image_id).camera_id for image_id in seed.reg_image_ids()
    }
    triangulation_options = pycolmap.IncrementalPipelineOptions()
    triangulation_options.fix_existing_frames = True
    triangulation_options.mapper.fix_existing_frames = True
    triangulation_options.constant_cameras = constant_cameras
    triangulation_options.mapper.constant_cameras = constant_cameras
    triangulation_options.ba_refine_principal_point = False
    triangulated_path = work_dir / "triangulated"
    sfm_phase("triangulation", "Triangulating fixed WorldMirror seed views", 20, 25, len(seed_names))
    stage_started = time.perf_counter()
    triangulated = pycolmap.triangulate_points(
        seed,
        database_path,
        image_path,
        triangulated_path,
        clear_points=True,
        options=triangulation_options,
        refine_intrinsics=False,
    )
    timings["seed_triangulation_seconds"] = time.perf_counter() - stage_started
    if triangulated.num_points3D() == 0:
        _request_independent_sfm_fallback(
            work_dir,
            reason="worldmirror_seed_triangulation_produced_no_points",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=sorted(seed_names - active_seed_names),
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=set(active_seed_names),
            timings=timings,
            total_started=total_started,
        )

    zero_track_seed_names = _zero_track_seed_names(
        triangulated, active_seed_names
    )
    _deregister_seed_frames(triangulated, zero_track_seed_names)
    active_seed_names = _registered_names(triangulated) & seed_names
    if len(active_seed_names) < 2:
        _request_independent_sfm_fallback(
            work_dir,
            reason="too_few_worldmirror_seeds_with_triangulated_tracks",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=sorted(seed_names - active_seed_names),
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=zero_track_seed_names,
            timings=timings,
            total_started=total_started,
        )
    # Persist the pruned input model. PyCOLMAP otherwise reloads the version
    # written before zero-track frames were removed.
    triangulated.write(str(triangulated_path))
    skipped_seed_names = sorted(seed_names - active_seed_names)
    active_seed_ratio = len(active_seed_names) / len(seed_names)
    if active_seed_ratio < args.min_active_seed_ratio:
        _request_independent_sfm_fallback(
            work_dir,
            reason="insufficient_connected_worldmirror_seed_tracks",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=skipped_seed_names,
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=zero_track_seed_names,
            timings=timings,
            total_started=total_started,
            details={
                "required_active_seed_ratio": args.min_active_seed_ratio,
                "seed_sparse_points": triangulated.num_points3D(),
            },
        )
    constant_cameras = {
        triangulated.image(image_id).camera_id
        for image_id in triangulated.reg_image_ids()
        if triangulated.image(image_id).name in active_seed_names
    }

    requested_keyframe_set = set(requested_keyframes) | active_seed_names
    main_map_names = [
        name for name in image_names if name in requested_keyframe_set
    ]
    if len(main_map_names) > args.main_map_max_images:
        raise SystemExit(
            "SfM main map exceeds the configured cap after retaining connected "
            f"WorldMirror seeds: {len(main_map_names)} > {args.main_map_max_images}"
        )

    mapping_options = _mapping_options(
        image_names=main_map_names,
        constant_cameras=constant_cameras,
        gpu_index=ba_gpu_index,
    )
    mapped_path = work_dir / "mapped"
    sfm_phase("main_map", "Registering main-map views to the fixed seed", 25, 60, len(main_map_names))
    stage_started = time.perf_counter()
    models = pycolmap.incremental_mapping(
        database_path,
        image_path,
        mapped_path,
        options=mapping_options,
        input_path=triangulated_path,
    )
    timings["main_map_registration_seconds"] = time.perf_counter() - stage_started
    if not models:
        raise SystemExit("COLMAP did not return an incrementally registered model")
    main_reconstruction = max(
        models.values(),
        key=lambda model: (model.num_reg_images(), model.num_points3D()),
    )
    bounded_model_path = work_dir / "bounded_main_model"
    bounded_model_path.mkdir()
    main_reconstruction.write(str(bounded_model_path))
    # PyCOLMAP's in-memory seeded mapper retains cache frames that are omitted
    # by the serialized reconstruction. Re-read the model before deciding
    # whether the bounded map actually registered enough cameras.
    main_reconstruction = pycolmap.Reconstruction(str(bounded_model_path))
    bounded_main_registered_images = len(_registered_names(main_reconstruction))
    bounded_main_registration_ratio = (
        bounded_main_registered_images / len(main_map_names)
    )
    main_model_source = "bounded-motion-clarity-keyframes"
    if bounded_main_registration_ratio < args.main_map_min_registration_ratio:
        _request_independent_sfm_fallback(
            work_dir,
            reason="fixed_seed_main_map_registration_ratio_below_threshold",
            input_images=len(image_names),
            seed_images=len(seed_names),
            active_seed_names=active_seed_names,
            skipped_seed_names=skipped_seed_names,
            disconnected_seed_names=disconnected_seed_names,
            zero_track_seed_names=zero_track_seed_names,
            timings=timings,
            total_started=total_started,
            details={
                "main_map_requested_images": len(main_map_names),
                "main_map_registered_images": bounded_main_registered_images,
                "main_map_registration_ratio": bounded_main_registration_ratio,
                "required_main_map_registration_ratio": (
                    args.main_map_min_registration_ratio
                ),
            },
        )
    main_model_path = work_dir / "main_model"
    main_model_path.mkdir()
    main_reconstruction.write(str(main_model_path))
    main_registered_names = _registered_names(main_reconstruction)
    missing_seed = sorted(active_seed_names - main_registered_names)
    if missing_seed:
        raise SystemExit(
            f"incremental mapping lost WorldMirror seed frames: {missing_seed[:5]}"
        )

    remaining_names = [
        name for name in image_names if name not in main_registered_names
    ]
    remaining_list_path = work_dir / "remaining_images.txt"
    remaining_list_path.write_text(
        "\n".join(remaining_names) + ("\n" if remaining_names else ""),
        encoding="utf-8",
    )
    registered_path = work_dir / "registered"
    registered_path.mkdir()
    sfm_phase("registration", "Registering remaining real frames", 60, 75, len(image_names), len(main_registered_names))
    if remaining_names:
        _run_command(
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
                ba_gpu_index,
                "--Mapper.ba_global_function_tolerance",
                "1e-6",
            ],
            "remaining_registration",
            timings,
        )
        registered = pycolmap.Reconstruction(str(registered_path))
    else:
        main_reconstruction.write(str(registered_path))
        registered = main_reconstruction

    all_triangulated_path = work_dir / "all_triangulated"
    sfm_phase("triangulation", "Triangulating all real frames", 75, 80, registered.num_reg_images())
    all_triangulation_options = pycolmap.IncrementalPipelineOptions()
    all_triangulation_options.fix_existing_frames = True
    all_triangulation_options.mapper.fix_existing_frames = True
    all_triangulation_options.constant_cameras = constant_cameras
    all_triangulation_options.mapper.constant_cameras = constant_cameras
    all_triangulation_options.ba_refine_principal_point = False
    all_triangulation_options.ba_use_gpu = True
    all_triangulation_options.ba_gpu_index = ba_gpu_index
    stage_started = time.perf_counter()
    reconstruction = pycolmap.triangulate_points(
        registered,
        database_path,
        image_path,
        all_triangulated_path,
        clear_points=True,
        options=all_triangulation_options,
        refine_intrinsics=False,
    )
    timings["all_view_triangulation_seconds"] = (
        time.perf_counter() - stage_started
    )

    stage_started = time.perf_counter()
    sfm_phase("bundle_adjustment", "Global bundle adjustment with the seed held fixed", 80, 90, reconstruction.num_reg_images())
    ba_summary = _fixed_seed_bundle_adjustment(
        reconstruction, active_seed_names, ba_gpu_index
    )
    timings["fixed_seed_global_ba_seconds"] = time.perf_counter() - stage_started
    if not ba_summary.is_solution_usable():
        raise SystemExit(
            "fixed-seed global bundle adjustment failed: "
            f"{ba_summary.brief_report()}"
        )
    reconstruction.update_point_3d_errors()

    registered_names = _registered_names(reconstruction)
    missing_seed = sorted(active_seed_names - registered_names)
    if missing_seed:
        raise SystemExit(
            f"final reconstruction lost WorldMirror seed frames: {missing_seed[:5]}"
        )
    extra_registered = _check_registered_extra_frames(
        work_dir,
        image_names=set(image_names),
        seed_names=seed_names,
        registered_names=registered_names,
        minimum=args.min_extra_registered,
        active_seed_names=active_seed_names,
        skipped_seed_names=skipped_seed_names,
        disconnected_seed_names=disconnected_seed_names,
        zero_track_seed_names=zero_track_seed_names,
        timings=timings,
        total_started=total_started,
    )

    final_sparse_path = work_dir / "final_sparse"
    final_sparse_path.mkdir()
    reconstruction.write(str(final_sparse_path))
    sfm_phase("undistortion", "Image undistortion", 90, 95, reconstruction.num_reg_images())
    stage_started = time.perf_counter()
    pycolmap.undistort_images(
        dataset_dir,
        final_sparse_path,
        image_path,
        output_type="COLMAP",
        copy_policy=pycolmap.FileCopyType.copy,
    )
    timings["image_undistortion_seconds"] = time.perf_counter() - stage_started
    shutil.copy2(gaussian_path, dataset_dir / "gaussians.ply")

    report = {
        "schema_version": 2,
        "method": "fixed-worldmirror-two-level-register-triangulate-fixed-seed-ba",
        "training_initialization": "ffgs",
        "worldmirror_initialization_used": True,
        "pycolmap_version": pycolmap.__version__,
        "cuda": bool(pycolmap.has_cuda),
        "input_images": len(image_names),
        "worldmirror_seed_images": len(seed_names),
        "active_worldmirror_seed_images": len(active_seed_names),
        "skipped_worldmirror_seed_images": len(skipped_seed_names),
        "skipped_worldmirror_seed_names": skipped_seed_names,
        "disconnected_worldmirror_seed_names": sorted(disconnected_seed_names),
        "zero_track_worldmirror_seed_names": sorted(zero_track_seed_names),
        "main_map_requested_images": len(main_map_names),
        "main_map_registered_images": bounded_main_registered_images,
        "main_map_registration_ratio": bounded_main_registration_ratio,
        "main_model_source": main_model_source,
        "adaptive_fallback": {"used": False},
        "remaining_requested_images": len(remaining_names),
        "registered_images": reconstruction.num_reg_images(),
        "additional_registered_images": len(extra_registered),
        "sparse_points": reconstruction.num_points3D(),
        "mean_track_length": reconstruction.compute_mean_track_length(),
        "mean_reprojection_error": reconstruction.compute_mean_reprojection_error(),
        "seed_cameras_fixed": True,
        "final_bundle_adjustment": {
            "backend": "CERES",
            "use_gpu": True,
            "gpu_index": ba_gpu_index,
            "fixed_seed_poses": len(active_seed_names),
            "summary": ba_summary.todict(),
        },
        "worldmirror_exported_names": exported_seed_names,
        "worldmirror_manifest_names": seed_name_order,
        "matching": matching_report,
        "timings": {
            **timings,
            "total_seconds": time.perf_counter() - total_started,
        },
        "additional_registered_names": extra_registered,
    }
    (work_dir / "registration.json").write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
