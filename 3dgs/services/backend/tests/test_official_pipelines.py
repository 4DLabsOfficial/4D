from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def source(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_scene_product_path_is_chunked_worldmirror_colmap_and_multigpu_gsplat() -> None:
    script = source("scripts/run_worldmirror_3dgs.sh")

    assert 'GPUS="${GPUS:-0,1,2,3}"' in script
    assert 'GSPLAT_BATCH_SIZE="${GSPLAT_BATCH_SIZE:-2}"' in script
    assert 'FORCE_SFM_INITIALIZATION="${FORCE_SFM_INITIALIZATION:-0}"' in script
    assert 'SFM_GPUS="${SFM_GPUS:-0,1,2,3}"' in script
    assert 'WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-4,5,7}"' in script
    assert 'WORKER_GPU_POOL="${WORKER_GPU_POOL:-0}"' in script
    assert (
        'COLMAP42_CUDSS_ROOT="${COLMAP42_CUDSS_ROOT:-$DATA_ROOT/toolchains/'
        'colmap4-ceres-cudss}"' in script
    )
    assert "verify_colmap42_cudss.py" in script
    assert "Falling back to CPU-based" in script
    assert 'ITERATIONS="${ITERATIONS:-10000}"' in script
    assert 'WORLDMIRROR_SAMPLE_FPS="${WORLDMIRROR_SAMPLE_FPS:-1}"' in script
    assert 'WORLDMIRROR_CHUNK_FRAMES="${WORLDMIRROR_CHUNK_FRAMES:-16}"' in script
    assert 'WORLDMIRROR_OVERLAP_FRAMES="${WORLDMIRROR_OVERLAP_FRAMES:-4}"' in script
    assert 'WORLDMIRROR_MAX_GAUSSIANS="${WORLDMIRROR_MAX_GAUSSIANS:-6000000}"' in script
    assert 'SH_DEGREE="${SH_DEGREE:-3}"' in script
    assert "prepare_worldmirror_chunks.py" in script
    assert "prepare_worldmirror_fallback_chunks.py" in script
    assert "select_worldmirror_fallback_candidates.py" in script
    assert "run_worldmirror_chunks.py" in script
    assert "select_sfm_keyframes.py" in script
    assert "run_colmap42_two_level.py" in script
    assert 'colmap42_two_level_manifest.json"' in script
    assert 'LOCAL_SFM_GPU_INDICES="$(seq -s, 0 "$((SFM_GPU_COUNT - 1))")"' in script
    assert '--gpu-index "$LOCAL_SFM_GPU_INDICES"' in script
    assert "--min-frames 300" in script
    assert "--max-frames 400" in script
    assert '--vocab-tree-path "$SFM_VOCAB_TREE_PATH"' in script
    assert "--sequential-overlap 30" in script
    assert "--loop-detection-period 10" in script
    assert "--loop-detection-num-images 50" in script
    assert "--loop-detection-min-index-distance 30" in script
    assert '--loop-detection-num-threads "$SFM_LOOP_DETECTION_NUM_THREADS"' in script
    assert "--recovery-min-registration-ratio 0.5" in script
    assert "--recovery-max-images 400" in script
    assert '--ba-gpu-index "$SFM_BA_GPU_INDEX"' in script
    assert 'export OMP_NUM_THREADS="$SFM_LOOP_DETECTION_NUM_THREADS"' in script
    assert "export OPENBLAS_NUM_THREADS=1" in script
    assert "run_worldmirror_precompute &" in script
    assert "run_two_level_sfm &" in script
    assert "align_worldmirror_chunks.py" in script
    assert script.count(
        'LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"'
    ) >= 4
    assert "--skip-failed" in script
    assert "--allow-empty" in script
    assert "--chunk-frames 8" in script
    assert "--overlap-frames 4" in script
    assert "merge_gaussian_chunks.py" in script
    assert 'TRAINING_INIT_TYPE="ffgs"' in script
    assert 'TRAINING_INIT_TYPE="sfm"' in script
    assert 'TRAINER_ENTRYPOINT="simple_trainer_worldmirror.py"' in script
    assert 'TRAINER_ENTRYPOINT="simple_trainer.py"' in script
    assert 'if [ "$FORCE_SFM_INITIALIZATION" = "1" ]; then' in script
    assert 'MERGE_SKIP_REASON="forced_sfm_initialization_for_ablation"' in script
    assert "SfM-only comparison excludes the WorldMirror prior" in script
    assert 'if [ "${#ALIGNED_GAUSSIANS[@]}" -eq 0 ]; then' in script
    assert 'exit 4\nfi\n"$REFINE_PYTHON" "$SCRIPT_DIR/merge_gaussian_chunks.py"' not in script
    assert '--init-type "$TRAINING_INIT_TYPE"' in script
    assert '--initialization "$TRAINING_INIT_TYPE"' in script
    assert '--fallback-alignment "$FALLBACK_ALIGNMENT_REPORT"' in script
    assert '"$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default' in script
    assert "export NCCL_CUMEM_ENABLE=0" in script
    assert "export NCCL_P2P_DISABLE=1" in script
    assert "export NCCL_IB_DISABLE=1" in script
    assert "export TORCH_NCCL_ASYNC_ERROR_HANDLING=1" in script
    assert '--max-steps "$ITERATIONS"' in script
    assert '--batch-size "$GSPLAT_BATCH_SIZE"' in script
    assert '--sh-degree "$SH_DEGREE"' in script
    assert "merge_distributed_gsplat.py" in script
    assert "render_distributed_gsplat_video.py" in script
    assert 'if [ "$TRAINING_INIT_TYPE" = "sfm" ]; then' in script
    assert "RENDER_COMMAND+=(--normalize-world-space)" in script

    renderer = source("scripts/render_distributed_gsplat_video.py")
    assert '"--normalize-world-space"' in renderer
    assert "normalize=args.normalize_world_space" in renderer
    assert '"normalize_world_space": args.normalize_world_space' in renderer

    summarizer = source("scripts/summarize_scene_hybrid.py")
    assert 'parser.add_argument("--elapsed-seconds-override", type=int)' in summarizer
    assert "rank < GPU_COUNT" in script
    assert "TRAIN_STEPS" not in script
    assert "--post-processing ppisp" not in script
    assert "WorldStereo" not in script

    matcher = source("scripts/run_colmap42_graphdeco.py")
    assert 'choices=("exhaustive", "sequential-loop")' in matcher
    assert "pairing_options.loop_detection = True" in matcher
    assert "pycolmap.match_sequential(" in matcher
    assert '"method": "sequential-vocab-tree-loop"' in matcher
    assert 'choices=("cpu-ceres", "gpu-ceres", "gpu-caspar")' in matcher
    assert "mapping_options.ba_use_gpu = True" in matcher
    assert "pycolmap.BundleAdjustmentBackend.CASPAR" in matcher

    two_level = source("scripts/run_colmap42_two_level.py")
    assert "mapping_options.image_names = keyframes" in two_level
    assert "mapping_options.multiple_models = True" in two_level
    assert "mapping_options.max_num_models = 5" in two_level
    assert "main_registered_names" in two_level
    assert "registration_candidates" in two_level
    assert '"image_registrator"' in two_level
    assert '"point_triangulator"' in two_level
    assert '"bundle_adjuster"' in two_level
    assert '"--BundleAdjustmentCeres.use_gpu"' in two_level
    assert '"gpu_sparse_solver": "cuDSS"' in two_level
    assert '"cpu_fallback_allowed": False' in two_level
    assert "pycolmap.match_image_pairs(" in two_level
    assert "for first, second in combinations(keyframes, 2)" in two_level
    assert "recovery_mapping_options.max_num_models = 5" in two_level
    assert '"bounded-cuda-exhaustive-recovery"' in two_level
    assert '"registration_recovery": registration_recovery' in two_level

    bootstrap = source("scripts/bootstrap_colmap42_cudss.sh")
    assert "colmap42-faiss-search-parameters.patch" in bootstrap
    faiss_patch = source("scripts/patches/colmap42-faiss-search-parameters.patch")
    assert "target_include_directories(colmap_retrieval SYSTEM BEFORE PRIVATE" in faiss_patch
    assert '"${faiss_SOURCE_DIR}"' in faiss_patch
    assert "target_include_directories(colmap_estimators SYSTEM BEFORE PRIVATE" in faiss_patch
    assert "COLMAP_CERES_INCLUDE_DIRS" in faiss_patch

    verifier = source("scripts/verify_colmap42_cudss.py")
    assert '"libceres.so" not in linkage' in verifier
    assert '"libcudss.so" not in linkage' in verifier
    assert 'from pycolmap import _core' in verifier


def test_scene_alignment_rejects_pure_rotation_camera_centers() -> None:
    adapter = source("scripts/align_worldmirror_gaussians.py")

    assert "target_variance" in adapter
    assert "target camera centers are degenerate" in adapter
    assert "insufficient translation" in adapter
    assert "max-median-center-error-ratio" in adapter
    assert "max-median-rotation-error-degrees" in adapter
    assert "unstable Sim(3) center fit" in adapter
    assert "unstable Sim(3) orientation fit" in adapter

    summary = source("scripts/summarize_scene_accuracy.py")
    assert 'parser.add_argument("--batch-size", type=int, required=True)' in summary
    assert 'choices=("ffgs", "sfm")' in summary
    assert '"initialization": args.initialization' in summary
    assert '"used_for_initialization": args.initialization == "ffgs"' in summary
    assert '"colmap42-two-level-gpu-ba-gsplat-default-sh3-multigpu"' in summary
    assert 'else "simple_trainer.py"' in summary
    assert 'global_batch_size = len(gpu_ids) * args.batch_size' in summary
    assert "16-frame-primary-with-8-frame-failed-interval-recovery" in summary
    assert '"primary": alignment' in summary
    assert '"fallback": fallback_alignment' in summary


def test_worldmirror_seed_registration_experiment_keeps_all_real_views() -> None:
    script = source("scripts/run_scene_hybrid_experiment.sh")
    assert 'GPUS="${GPUS:-0,1,2,3}"' in script
    assert 'GSPLAT_BATCH_SIZE="${GSPLAT_BATCH_SIZE:-2}"' in script
    assert 'WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-5}"' in script
    assert '[[ "${JOB_ID:-}" =~ ^[0-9a-f]{32}$ ]]' in script
    assert 'STORAGE_ROOT="${STORAGE_ROOT:-/data1/3dgs}"' in script
    assert '${SCENE_JOBS_ROOT:-$STORAGE_ROOT/3dgs_app/jobs}/$JOB_ID' in script
    assert '[ "$INPUT_PARENT" != "$PROJECT_DIR/source" ]' in script
    assert '[[ "$INPUT_BASENAME" != input.* ]]' in script
    assert '! -name source ! -name logs' in script
    assert 'WORLDMIRROR_MIN_FRAMES="${WORLDMIRROR_MIN_FRAMES:-8}"' in script
    assert 'WORLDMIRROR_MAX_FRAMES="${WORLDMIRROR_MAX_FRAMES:-32}"' in script
    assert 'WORLDMIRROR_MAX_GAUSSIANS="${WORLDMIRROR_MAX_GAUSSIANS:-5000000}"' in script
    assert 'EXPECTED_WM_GPUS=1' in script
    assert 'if [ "$RUN_PHASE" != all ]; then EXPECTED_WM_GPUS=2; fi' in script
    assert 'if [ "$WORLDMIRROR_GPU_COUNT" -ne "$EXPECTED_WM_GPUS" ]; then' in script
    assert 'WorldMirror GPU must be disjoint from gsplat GPUs' in script
    assert '--worldmirror-frame-multiple 1' in script
    assert '--worldmirror-aligned-max-frames "$WORLDMIRROR_MAX_FRAMES"' in script
    assert '"$WORLDMIRROR_PYTHON"' in script
    assert '-m hyworld2.worldrecon.pipeline' in script
    assert '--compress_gs_max_points "$WORLDMIRROR_MAX_GAUSSIANS"' in script
    assert 'if [ "$RUN_PHASE" = worldmirror ]; then' in script
    assert "--use_fsdp" in script
    assert "--nproc_per_node=2" in script
    assert 'DENSE_FPS="${DENSE_FPS:-8}"' in script
    assert 'DENSE_MAX_FRAMES="${DENSE_MAX_FRAMES:-1000}"' in script
    assert 'TRAIN_STEPS="$EFFECTIVE_TRAINING_STEPS"' in script
    assert (
        "worldmirror-stage3-majority-aligned-or-sfm-or-native-"
        "gsplat-sh3-10k"
    ) in script
    assert "colmap42-gpu-ba-gsplat-sh3-10k" not in script
    assert "verify_colmap42_cudss.py" in script
    assert (
        'COLMAP42_CUDSS_ROOT="${COLMAP42_CUDSS_ROOT:-$DATA_ROOT/toolchains/'
        'colmap4-ceres-cudss}"' in script
    )
    assert "SFM_MATCHING_METHOD=sequential-loop" in script
    assert '--matching-method "$SFM_MATCHING_METHOD"' in script
    assert '${SFM_SMALL_IMAGES_EXHAUSTIVE:-0}' in script
    assert '--vocab-tree-path "$SFM_VOCAB_TREE_PATH"' in script
    assert 'SFM_MAIN_MAP_MAX_FRAMES="${SFM_MAIN_MAP_MAX_FRAMES:-400}"' in script
    assert (
        'SFM_FALLBACK_MIN_REGISTRATION_RATIO="${SFM_FALLBACK_MIN_REGISTRATION_RATIO:-0.55}"'
        in script
    )
    assert 'SFM_FALLBACK_MAX_MISSING_RUN="${SFM_FALLBACK_MAX_MISSING_RUN:-160}"' in script
    assert '--order-manifest "$FRAME_MANIFEST"' in script
    assert '--required-manifest "$FRAME_MANIFEST"' in script
    assert '--keyframe-manifest "$SFM_KEYFRAME_MANIFEST"' in script
    assert 'if [ "$REGISTRATION_STATUS" -eq 42 ]; then' in script
    assert '"$SCRIPT_DIR/run_colmap42_two_level.py"' in script
    assert '--image-order-manifest "$FRAME_MANIFEST"' in script
    assert '"$SCRIPT_DIR/align_worldmirror_gaussians.py"' in script
    assert (
        'WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO="${WORLDMIRROR_ALIGNMENT_'
        'RANSAC_THRESHOLD_RATIO:-0.08}"' in script
    )
    assert 'WORLDMIRROR_ALIGNMENT_MIN_INLIERS="${WORLDMIRROR_ALIGNMENT_MIN_INLIERS:-6}"' in script
    assert (
        'WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO="${WORLDMIRROR_'
        'ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO:-0.08}"' in script
    )
    assert (
        'WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES="${WORLDMIRROR_'
        'ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES:-6.0}"' in script
    )
    assert '--min-inliers "$WORLDMIRROR_ALIGNMENT_MIN_INLIERS"' in script
    assert '--data-dir "$ACTIVE_DATASET_DIR"' in script
    assert 'TRAINING_INIT_TYPE="${FALLBACK_TRAINING_SELECTION[0]}"' in script
    assert 'TRAINER_ENTRYPOINT="simple_trainer.py"' in script
    assert 'NATIVE_WORLDMIRROR_DATASET="$PROJECT_DIR/native-worldmirror-dataset"' in script
    assert 'native-worldmirror)' in script
    assert '--min-sfm-registration-ratio "$SFM_FALLBACK_MIN_REGISTRATION_RATIO"' in script
    assert '--max-sfm-missing-run "$SFM_FALLBACK_MAX_MISSING_RUN"' in script
    assert '"$REGISTRATION_DIR/seed"' in script
    assert '"$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default' in script
    assert '--init-type "$TRAINING_INIT_TYPE"' in script
    assert 'RENDER_COMMAND+=(--normalize-world-space)' in script
    assert '--batch-size "$GSPLAT_BATCH_SIZE"' in script
    assert "export NCCL_CUMEM_ENABLE=0" in script
    assert "export NCCL_P2P_DISABLE=1" in script
    assert "export NCCL_IB_DISABLE=1" in script
    assert '--sh-degree "$SH_DEGREE"' in script
    assert "render_distributed_gsplat_video.py" in script

    summarizer = source("scripts/summarize_scene_hybrid.py")
    assert 'parser.add_argument("--batch-size", type=int, required=True)' in summarizer
    assert '"schema_version": 4' in summarizer
    assert '"algorithm": registration["method"]' in summarizer
    assert '"training_initialization": registration.get(' in summarizer
    assert '"training_dataset": registration.get(' in summarizer
    assert '"independent_sfm": registration.get(' in summarizer
    assert '"batch_size_per_gpu": args.batch_size' in summarizer
    assert '"global_batch_size": args.gpu_count * args.batch_size' in summarizer
    assert 'args.training_steps * args.gpu_count * args.batch_size' in summarizer

    adapter = source("scripts/register_scene_frames.py")
    assert 'choices=("exhaustive", "sequential-loop")' in adapter
    assert "pycolmap.match_sequential(" in adapter
    assert "options.ba_use_gpu = True" in adapter
    assert "_verified_image_ids(database_path)" in adapter
    assert '"image_registrator"' in adapter
    assert "_fixed_seed_bundle_adjustment(" in adapter
    assert "config.set_constant_rig_from_world_pose(frame_id)" in adapter
    assert "_request_independent_sfm_fallback(" in adapter
    assert "INDEPENDENT_SFM_FALLBACK_EXIT_CODE = 42" in adapter
    assert "continuous-all-frames-deferred-global-ba" not in adapter
    assert adapter.count("default=str") == 2

    two_level = source("scripts/run_colmap42_two_level.py")
    assert 'parser.add_argument(\n        "--image-order-manifest"' in two_level
    assert "image_names=all_images" in two_level
    assert "pycolmap.match_image_pairs(" in two_level
    assert "for first, second in combinations(keyframes, 2)" in two_level
    assert "pycolmap.match_exhaustive(" not in two_level
    assert "def temporal_coverage(" in two_level
    assert '"temporal_coverage": final_temporal_coverage' in two_level

    alignment = source("scripts/align_worldmirror_gaussians.py")
    assert 'match_mode = "exact-image-name"' in alignment
    assert '"exact_name_correspondences": exact_name_matches' in alignment

    selector = source("scripts/prepare_scene_hybrid_frames.py")
    assert "source_frame_index" in selector
    assert "def _align_worldmirror_selection(" in selector
    assert '"worldmirror_gpu_alignment": gpu_alignment' in selector
    assert 'key=lambda entry: (int(entry["source_frame_index"]), entry["name"])' in selector


def test_worker_does_not_inject_legacy_algorithm_switches() -> None:
    worker = source("services/backend/src/gsplat_service/pipeline.py")

    for variable in ("SFM_BACKEND", "TRAINING_VARIANT", "USE_PPISP"):
        assert variable not in worker
