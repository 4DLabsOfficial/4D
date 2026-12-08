#!/usr/bin/env bash
set -Eeuo pipefail

# Stage3 majority-aligned adaptive hybrid pipeline:
#   1. run the validated official WorldMirror 2.0 path once on its native
#      motion-aware 8-32 frame set, preserving one coherent camera frame;
#   2. use its cameras as fixed SfM seeds when the seed graph is healthy;
#      otherwise build the proven two-level independent SfM and accept a
#      whole-model WorldMirror Sim(3) only when it passes strict geometry gates;
#   3. refine the accepted WorldMirror prior, or verified SfM points when a
#      single global Sim(3) does not exist, against all registered real views.
#
# The same entrypoint is used for isolated experiments and production jobs.
# Production compatibility is deliberately narrow: the worker may pre-create
# only its source and log directories under the canonical jobs root.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

if [ "$#" -ne 2 ]; then
    echo "Usage: GPUS=0,1,2,3 WORLDMIRROR_GPUS=5 $0 INPUT_VIDEO_OR_IMAGE_DIR PROJECT_DIR" >&2
    exit 1
fi

INPUT_VIDEO="$(realpath -- "$1")"
PROJECT_DIR="$(realpath -m -- "$2")"
DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
STORAGE_ROOT="${STORAGE_ROOT:-/data1/3dgs}"
GPUS="${GPUS:-0,1,2,3}"
GSPLAT_BATCH_SIZE="${GSPLAT_BATCH_SIZE:-2}"
WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-}"
ROTATION="${ROTATION:-auto}"
RUN_PHASE="${SCENE_HYBRID_PHASE:-all}"
PIPELINE_VARIANT="${SCENE_HYBRID_VARIANT:-stage4}"
case "$PIPELINE_VARIANT" in
    stage4|stage5) ;;
    *) echo "Unknown scene pipeline variant: $PIPELINE_VARIANT" >&2; exit 2 ;;
esac
if [ "$PIPELINE_VARIANT" = stage5 ] && [ "$RUN_PHASE" = all ]; then
    echo "Stage5 requires phased execution with GPU leases" >&2
    exit 2
fi
case "$RUN_PHASE" in
    all|prepare|worldmirror|features|matching|mapping|training|merge|render) ;;
    *) echo "Unknown scene pipeline phase: $RUN_PHASE" >&2; exit 2 ;;
esac
is_phase() { [ "$RUN_PHASE" = all ] || [ "$RUN_PHASE" = "$1" ]; }
if [ "$RUN_PHASE" != all ]; then
    # Only the lease-owning supervisor may bypass the legacy whole-job lock.
    if ! [[ "${STAGE4_ATTEMPT_TOKEN:-}" =~ ^[0-9a-f]{32}$ ]]; then
        echo "A stage4 attempt token is required for phased execution" >&2
        exit 2
    fi
    WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-4,5}"
    WORLDMIRROR_MAX_FRAMES="${WORLDMIRROR_MAX_FRAMES:-64}"
else
    WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-5}"
fi

WORLDMIRROR_PYTHON="${WORLDMIRROR_PYTHON:-$DATA_ROOT/conda_envs/hyworld2/bin/python}"
WORLDMIRROR_REPO="${WORLDMIRROR_REPO:-$DATA_ROOT/projects/3dgs-deps/HY-World-2.0}"
WORLDMIRROR_MODEL_ROOT="${WORLDMIRROR_MODEL_ROOT:-$STORAGE_ROOT/models/HY-World-2.0}"
COLMAP42_CUDSS_ROOT="${COLMAP42_CUDSS_ROOT:-$DATA_ROOT/toolchains/colmap4-ceres-cudss}"
COLMAP42_PYTHON="${COLMAP42_PYTHON:-$COLMAP42_CUDSS_ROOT/venv/bin/python}"
COLMAP42_BIN="${COLMAP42_BIN:-$COLMAP42_CUDSS_ROOT/prefix/bin/colmap}"
COLMAP42_LIBRARY_PATH="${COLMAP42_LIBRARY_PATH:-$COLMAP42_CUDSS_ROOT/prefix/lib:$COLMAP42_CUDSS_ROOT/prefix/thirdparty:$DATA_ROOT/conda_envs/colmap4/lib:$DATA_ROOT/conda_envs/gsplat-ppisp/lib:$DATA_ROOT/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib}"
REFINE_PYTHON="${WORLDMIRROR_REFINE_PYTHON:-$DATA_ROOT/venvs/worldmirror-refine/bin/python}"
REFINE_REPO="${WORLDMIRROR_REFINE_REPO:-$DATA_ROOT/projects/3dgs-deps/HunyuanWorld-Mirror}"
PYCOLMAP2_ROOT="${WORLDMIRROR_PYCOLMAP_ROOT:-$DATA_ROOT/projects/3dgs-deps/pycolmap2-rmbrualla}"

TARGET_SIZE="${TARGET_SIZE:-952}"
DENSE_MAX_EDGE="${DENSE_MAX_EDGE:-0}"
SFM_MAX_IMAGE_SIZE="${SFM_MAX_IMAGE_SIZE:--1}"
SFM_MAX_NUM_FEATURES="${SFM_MAX_NUM_FEATURES:-8192}"
SFM_FALLBACK_CAMERA="${SFM_FALLBACK_CAMERA:-OPENCV}"
WORLDMIRROR_MIN_FRAMES="${WORLDMIRROR_MIN_FRAMES:-8}"
WORLDMIRROR_MAX_FRAMES="${WORLDMIRROR_MAX_FRAMES:-32}"
WORLDMIRROR_MAX_GAUSSIANS="${WORLDMIRROR_MAX_GAUSSIANS:-5000000}"
DENSE_FPS="${DENSE_FPS:-8}"
DENSE_MAX_FRAMES="${DENSE_MAX_FRAMES:-1000}"
CLARITY_WINDOW="${CLARITY_WINDOW:-2}"
EFFECTIVE_TRAINING_STEPS="${EFFECTIVE_TRAINING_STEPS:-10000}"
MIN_EXTRA_REGISTERED="${MIN_EXTRA_REGISTERED:-8}"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"
SH_DEGREE="${SH_DEGREE:-3}"
SH_DEGREE_INTERVAL="${SH_DEGREE_INTERVAL:-1000}"
GSPLAT_PRUNE_OPA="${GSPLAT_PRUNE_OPA:-0.005}"
SFM_LOOP_DETECTION_NUM_THREADS="${SFM_LOOP_DETECTION_NUM_THREADS:-8}"
SFM_VOCAB_TREE_PATH="${SFM_VOCAB_TREE_PATH:-$STORAGE_ROOT/models/COLMAP/$COLMAP_VOCAB_TREE_FILENAME}"
SFM_MAIN_MAP_MIN_FRAMES="${SFM_MAIN_MAP_MIN_FRAMES:-300}"
SFM_MAIN_MAP_MAX_FRAMES="${SFM_MAIN_MAP_MAX_FRAMES:-400}"
SFM_MAIN_MAP_MIN_OUTPUT_FPS="${SFM_MAIN_MAP_MIN_OUTPUT_FPS:-3}"
SFM_MAIN_MAP_MIN_REGISTRATION_RATIO="${SFM_MAIN_MAP_MIN_REGISTRATION_RATIO:-0.5}"
SFM_FALLBACK_MIN_REGISTRATION_RATIO="${SFM_FALLBACK_MIN_REGISTRATION_RATIO:-0.55}"
SFM_FALLBACK_MAX_MISSING_RUN="${SFM_FALLBACK_MAX_MISSING_RUN:-160}"
WORLDMIRROR_ALIGNMENT_MAX_TARGET_INDEX_DISTANCE="${WORLDMIRROR_ALIGNMENT_MAX_TARGET_INDEX_DISTANCE:-8}"
WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO="${WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO:-0.08}"
WORLDMIRROR_ALIGNMENT_MIN_INLIERS="${WORLDMIRROR_ALIGNMENT_MIN_INLIERS:-6}"
WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO="${WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO:-0.08}"
WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES="${WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES:-6.0}"

CACHE_ROOT="${SCENE_HYBRID_CACHE_ROOT:-$STORAGE_ROOT/.cache/scene-hybrid}"
INPUT_DIR="$PROJECT_DIR/input"
WORLDMIRROR_INPUT_DIR="$PROJECT_DIR/frames/worldmirror"
DENSE_INPUT_DIR="$PROJECT_DIR/frames/dense"
FRAME_MANIFEST="$PROJECT_DIR/frames/manifest.json"
SFM_KEYFRAME_DIR="$PROJECT_DIR/frames/sfm-keyframes"
SFM_KEYFRAME_MANIFEST="$PROJECT_DIR/frames/sfm-keyframes.json"
SFM_KEYFRAME_METRICS="$PROJECT_DIR/frames/sfm-keyframes.csv"
WORLDMIRROR_DIR="$PROJECT_DIR/worldmirror"
REGISTRATION_DIR="$PROJECT_DIR/registration"
DATASET_DIR="$PROJECT_DIR/dataset"
FALLBACK_SFM_DIR="$PROJECT_DIR/fallback-sfm"
NATIVE_WORLDMIRROR_DATASET="$PROJECT_DIR/native-worldmirror-dataset"
FALLBACK_ALIGNMENT_REPORT="$REGISTRATION_DIR/worldmirror_alignment.json"
REFINE_DIR="$PROJECT_DIR/refined"
FULL_EVAL_DIR="$PROJECT_DIR/full-eval"
RESULT_DIR="$PROJECT_DIR/results"
LOG_DIR="$PROJECT_DIR/logs"
START_EPOCH="$(date +%s)"

emit_event() {
    local stage="$1"
    local progress="$2"
    local message="$3"
    printf '@@GSPLAT_EVENT\t%s\t%s\t%s\n' "$stage" "$progress" "$message"
}

case "$PROJECT_DIR" in
    "$DATA_ROOT"/*|/data/*|/data1/*) ;;
    *)
        echo "PROJECT_DIR must be located below /data or /data1: $PROJECT_DIR" >&2
        exit 2
        ;;
esac
case "$ROTATION" in
    auto|0|90|180|270) ;;
    *)
        echo "ROTATION must be one of auto, 0, 90, 180, 270; got: $ROTATION" >&2
        exit 2
        ;;
esac
if [ ! -f "$INPUT_VIDEO" ] && [ ! -d "$INPUT_VIDEO" ]; then
    echo "Input video or image directory not found: $INPUT_VIDEO" >&2
    exit 2
fi
INPUT_KIND=video
if [ -d "$INPUT_VIDEO" ]; then
    INPUT_KIND=images
    if [ "$ROTATION" != auto ]; then
        echo "Image directories do not support video rotation overrides" >&2
        exit 2
    fi
fi
SFM_MATCHING_METHOD=sequential-loop
if [ "$INPUT_KIND" = images ] && [ "${SFM_SMALL_IMAGES_EXHAUSTIVE:-0}" = 1 ]; then
    SOURCE_IMAGE_COUNT="$(find "$INPUT_VIDEO" -maxdepth 1 -type f \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.webp' \) | wc -l)"
    if [ "$SOURCE_IMAGE_COUNT" -le "$SFM_MAIN_MAP_MAX_FRAMES" ]; then
        SFM_MATCHING_METHOD=exhaustive
    fi
fi
if [ "$RUN_PHASE" != all ] && [ "$RUN_PHASE" != prepare ]; then
    if [ ! -s "$PROJECT_DIR/stage4.prepared" ] || \
       [ "$(head -n 1 "$PROJECT_DIR/stage4.prepared")" != "$INPUT_VIDEO" ]; then
        echo "Missing or mismatched stage4 preparation receipt" >&2; exit 3
    fi
elif [ -e "$PROJECT_DIR" ]; then
    WORKER_PROJECT_DIR=""
    if [[ "${JOB_ID:-}" =~ ^[0-9a-f]{32}$ ]]; then
        WORKER_PROJECT_DIR="$(realpath -m -- "${SCENE_JOBS_ROOT:-$STORAGE_ROOT/3dgs_app/jobs}/$JOB_ID")"
    fi
    INPUT_PARENT="$(dirname -- "$INPUT_VIDEO")"
    INPUT_BASENAME="$(basename -- "$INPUT_VIDEO")"
    UNEXPECTED_ENTRY="$(
        find "$PROJECT_DIR" -mindepth 1 -maxdepth 1 \
            ! -name source ! -name logs -print -quit
    )"
    if [ ! -d "$PROJECT_DIR" ] || \
       [ "$PROJECT_DIR" != "$WORKER_PROJECT_DIR" ] || \
       [ "$INPUT_PARENT" != "$PROJECT_DIR/source" ] || \
       [[ "$INPUT_BASENAME" != input.* ]] || \
       [ -n "$UNEXPECTED_ENTRY" ]; then
        echo "Refusing to overwrite an existing experiment: $PROJECT_DIR" >&2
        exit 3
    fi
    echo "Using production worker workspace: $PROJECT_DIR"
fi

# CLI image experiments and API video tasks share the same physical GPU pool.
# Serialize their complete pipelines without restarting any production worker.
if [ "$RUN_PHASE" = all ]; then
SCENE_GPU_LOCK_FILE="${SCENE_GPU_LOCK_FILE:-$STORAGE_ROOT/3dgs_app/locks/scene-accuracy.lock}"
case "$SCENE_GPU_LOCK_FILE" in
    "$DATA_ROOT"/*|/data/*|/data1/*) ;;
    *) echo "Scene GPU lock must be below /data or /data1" >&2; exit 2 ;;
esac
mkdir -p "$(dirname -- "$SCENE_GPU_LOCK_FILE")"
exec 9>"$SCENE_GPU_LOCK_FILE"
if ! flock -n 9; then
    emit_event extracting_frames 0 "Waiting for GPU resources"
    flock 9
fi
fi

IFS=',' read -r -a GPU_IDS <<< "$GPUS"
GPU_COUNT="${#GPU_IDS[@]}"
if [ "$GPU_COUNT" -lt 2 ]; then
    echo "The hybrid experiment requires at least two GPUs; got: $GPUS" >&2
    exit 2
fi
declare -A SEEN_GPUS=()
for gpu_id in "${GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]]; then
        echo "GPU IDs must be unique integers from 0 through 7; got: $GPUS" >&2
        exit 2
    fi
    if [ -n "${SEEN_GPUS[$gpu_id]:-}" ]; then
        echo "Duplicate GPU ID in GPUS: $GPUS" >&2
        exit 2
    fi
    SEEN_GPUS[$gpu_id]=1
done
if ! [[ "$GSPLAT_BATCH_SIZE" =~ ^[1-9][0-9]*$ ]]; then
    echo "GSPLAT_BATCH_SIZE must be a positive integer" >&2
    exit 2
fi
if ! [[ "$SFM_MAIN_MAP_MIN_FRAMES" =~ ^[1-9][0-9]*$ ]] || \
   ! [[ "$SFM_MAIN_MAP_MAX_FRAMES" =~ ^[1-9][0-9]*$ ]] || \
   [ "$SFM_MAIN_MAP_MIN_FRAMES" -lt 20 ] || \
   [ "$SFM_MAIN_MAP_MIN_FRAMES" -gt "$SFM_MAIN_MAP_MAX_FRAMES" ] || \
   [ "$SFM_MAIN_MAP_MAX_FRAMES" -gt 400 ]; then
    echo "SfM main-map bounds must satisfy 20 <= min <= max <= 400" >&2
    exit 2
fi
if ! [[ "$SFM_FALLBACK_MIN_REGISTRATION_RATIO" =~ ^(0([.][0-9]+)?|1([.]0+)?)$ ]] || \
   ! [[ "$SFM_FALLBACK_MAX_MISSING_RUN" =~ ^[0-9]+$ ]]; then
    echo "SfM fallback gates must be a ratio in [0,1] and a non-negative integer" >&2
    exit 2
fi
if ! [[ "$WORLDMIRROR_ALIGNMENT_MAX_TARGET_INDEX_DISTANCE" =~ ^[0-9]+$ ]] || \
   ! [[ "$WORLDMIRROR_ALIGNMENT_MIN_INLIERS" =~ ^[3-9][0-9]*$ ]] || \
   ! [[ "$WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO" =~ ^0([.][0-9]+)?$ ]] || \
   ! [[ "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO" =~ ^0([.][0-9]+)?$ ]] || \
   ! [[ "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
    echo "WorldMirror alignment gates are invalid" >&2
    exit 2
fi
IFS=',' read -r -a WORLDMIRROR_GPU_IDS <<< "$WORLDMIRROR_GPUS"
WORLDMIRROR_GPU_COUNT="${#WORLDMIRROR_GPU_IDS[@]}"
EXPECTED_WM_GPUS=1
if [ "$RUN_PHASE" != all ]; then EXPECTED_WM_GPUS=2; fi
if [ "$PIPELINE_VARIANT" = stage5 ]; then EXPECTED_WM_GPUS=1; fi
if [ "$WORLDMIRROR_GPU_COUNT" -ne "$EXPECTED_WM_GPUS" ]; then
    echo "WorldMirror requires $EXPECTED_WM_GPUS GPUs for phase $RUN_PHASE; got: $WORLDMIRROR_GPUS" >&2
    exit 2
fi
declare -A SEEN_WORLDMIRROR_GPUS=()
for gpu_id in "${WORLDMIRROR_GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${SEEN_WORLDMIRROR_GPUS[$gpu_id]:-}" ]; then
        echo "WorldMirror GPU IDs must be unique integers from 0 through 7: $WORLDMIRROR_GPUS" >&2
        exit 2
    fi
    SEEN_WORLDMIRROR_GPUS[$gpu_id]=1
    if [ -n "${SEEN_GPUS[$gpu_id]:-}" ]; then
        echo "WorldMirror GPU must be disjoint from gsplat GPUs: $gpu_id is in $GPUS" >&2
        exit 2
    fi
done

SFM_VISIBLE_GPUS="${GPU_IDS[0]}"
SFM_LOCAL_GPUS=0
RENDER_GPU="${GPU_IDS[0]}"
if [ "$RUN_PHASE" != all ]; then
    if [ "$GPU_COUNT" -ne 4 ] || [ "$GSPLAT_BATCH_SIZE" -ne 2 ]; then
        echo "Stage4 requires four gsplat ranks with batch two" >&2; exit 2
    fi
    PHASE_GPUS="${CUDA_VISIBLE_DEVICES:-}"
    for allocation in "$PHASE_GPUS" "$GPUS" "$WORLDMIRROR_GPUS"; do
        if [[ "$allocation" =~ (^|,)[67](,|$) ]]; then
            echo "GPU6/GPU7 are excluded by the owner's instruction" >&2; exit 2
        fi
    done
    case "$RUN_PHASE" in
        prepare|merge)
            if [ -n "$PHASE_GPUS" ]; then echo "CPU phase must not lease GPUs" >&2; exit 2; fi ;;
        worldmirror)
            if [ "$PHASE_GPUS" != "$WORLDMIRROR_GPUS" ]; then
                echo "WorldMirror lease mismatch" >&2; exit 2
            fi ;;
        training)
            if [ "$PHASE_GPUS" != "$GPUS" ]; then echo "Training lease mismatch" >&2; exit 2; fi ;;
        features|matching|mapping|render)
            if ! [[ "$PHASE_GPUS" =~ ^[0-7](,[0-7])?$ ]]; then
                echo "Invalid stage GPU lease: $PHASE_GPUS" >&2; exit 2
            fi
            if [[ "$PHASE_GPUS" = *,* ]]; then
                if [ "$RUN_PHASE" = mapping ] || [ "$RUN_PHASE" = render ] || \
                   [ "${PHASE_GPUS%,*}" = "${PHASE_GPUS#*,}" ]; then
                    echo "Invalid single-stage GPU count" >&2; exit 2
                fi
                SFM_LOCAL_GPUS=0,1
            fi
            SFM_VISIBLE_GPUS="$PHASE_GPUS"
            RENDER_GPU="$PHASE_GPUS" ;;
    esac
fi

if is_phase prepare; then
for executable in "$WORLDMIRROR_PYTHON" "$COLMAP42_PYTHON" "$REFINE_PYTHON"; do
    if [ ! -x "$executable" ]; then
        echo "Required Python environment is unavailable: $executable" >&2
        exit 2
    fi
done
for required in \
    "$WORLDMIRROR_REPO/hyworld2/worldrecon/pipeline.py" \
    "$WORLDMIRROR_MODEL_ROOT/HY-WorldMirror-2.0/model.safetensors" \
    "$SFM_VOCAB_TREE_PATH" \
    "$SCRIPT_DIR/select_sfm_keyframes.py" \
    "$SCRIPT_DIR/run_colmap42_two_level.py" \
    "$SCRIPT_DIR/align_worldmirror_gaussians.py" \
    "$SCRIPT_DIR/compose_stage2_fallback_report.py" \
    "$REFINE_REPO/submodules/gsplat/examples/simple_trainer_worldmirror.py" \
    "$PYCOLMAP2_ROOT/pycolmap2/__init__.py"; do
    if [ ! -f "$required" ]; then
        echo "Required dependency is unavailable: $required" >&2
        exit 2
    fi
done
LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/verify_colmap42_cudss.py" \
    --colmap "$COLMAP42_BIN" \
    --toolchain-root "$COLMAP42_CUDSS_ROOT"

HY_WORLD_REVISION="$(git -C "$WORLDMIRROR_REPO" rev-parse HEAD)"
REFINE_REVISION="$(git -C "$REFINE_REPO" rev-parse HEAD)"
if [ "$HY_WORLD_REVISION" != "$HY_WORLD_COMMIT" ]; then
    echo "HY-World revision mismatch: $HY_WORLD_REVISION" >&2
    exit 2
fi
if [ "$REFINE_REVISION" != "$WORLDMIRROR_REFINE_COMMIT" ]; then
    echo "WorldMirror refinement revision mismatch: $REFINE_REVISION" >&2
    exit 2
fi
if ! git -C "$WORLDMIRROR_REPO" diff --ignore-submodules=dirty --quiet HEAD -- .; then
    echo "Refusing to run modified HY-World upstream sources" >&2
    exit 2
fi
if ! git -C "$REFINE_REPO" diff --ignore-submodules=dirty --quiet HEAD -- .; then
    echo "Refusing to run modified WorldMirror refinement sources" >&2
    exit 2
fi
fi

# Match the validated scene profile: 10K optimizer updates on every rank and
# batch two per rank.  Four ranks therefore process 80K real-view observations,
# which normalizes the training budget used by the current production stage.
TRAIN_STEPS="$EFFECTIVE_TRAINING_STEPS"
FINAL_STEP=$((TRAIN_STEPS - 1))
mkdir -p \
    "$INPUT_DIR" \
    "$LOG_DIR" \
    "$RESULT_DIR" \
    "$CACHE_ROOT/huggingface" \
    "$CACHE_ROOT/torch_extensions" \
    "$CACHE_ROOT/tmp" \
    "$CACHE_ROOT/cuda"

if is_phase prepare; then
MODEL_INPUT="$INPUT_DIR/video.mp4"
if [ "$INPUT_KIND" = images ]; then
    MODEL_INPUT="$INPUT_VIDEO"
elif [ "$ROTATION" = "auto" ]; then
    ln -s "$INPUT_VIDEO" "$MODEL_INPUT"
else
    case "$ROTATION" in
        0) ROTATION_FILTER="null" ;;
        90) ROTATION_FILTER="transpose=clock" ;;
        180) ROTATION_FILTER="hflip,vflip" ;;
        270) ROTATION_FILTER="transpose=cclock" ;;
    esac
    ffmpeg -hide_banner -loglevel warning -y -noautorotate \
        -i "$INPUT_VIDEO" -map 0:v:0 -an -vf "$ROTATION_FILTER" \
        -c:v libx264 -preset fast -crf 18 -pix_fmt yuv420p \
        -metadata:s:v:0 rotate=0 -movflags +faststart "$MODEL_INPUT" \
        > "$LOG_DIR/00_orientation.log" 2>&1
fi

if [ "$INPUT_KIND" = video ]; then
    sha256sum "$INPUT_VIDEO" > "$PROJECT_DIR/input_video.sha256"
fi
{
    printf 'input_kind=%q\n' "$INPUT_KIND"
    printf 'algorithm=%q\n' \
        "worldmirror-stage3-majority-aligned-or-sfm-or-native-gsplat-sh3-10k"
    printf 'input_video=%q\n' "$INPUT_VIDEO"
    printf 'project_dir=%q\n' "$PROJECT_DIR"
    printf 'gpus=%q\n' "$GPUS"
    printf 'gpu_count=%q\n' "$GPU_COUNT"
    printf 'worldmirror_gpus=%q\n' "$WORLDMIRROR_GPUS"
    printf 'worldmirror_gpu_count=%q\n' "$WORLDMIRROR_GPU_COUNT"
    printf 'precision=%q\n' "bf16"
    printf 'worldmirror_min_frames=%q\n' "$WORLDMIRROR_MIN_FRAMES"
    printf 'worldmirror_max_frames=%q\n' "$WORLDMIRROR_MAX_FRAMES"
    printf 'worldmirror_max_gaussians=%q\n' "$WORLDMIRROR_MAX_GAUSSIANS"
    printf 'target_size=%q\n' "$TARGET_SIZE"
    printf 'dense_fps=%q\n' "$DENSE_FPS"
    printf 'dense_max_frames=%q\n' "$DENSE_MAX_FRAMES"
    printf 'sfm_main_map_min_frames=%q\n' "$SFM_MAIN_MAP_MIN_FRAMES"
    printf 'sfm_main_map_max_frames=%q\n' "$SFM_MAIN_MAP_MAX_FRAMES"
    printf 'sfm_main_map_min_output_fps=%q\n' "$SFM_MAIN_MAP_MIN_OUTPUT_FPS"
    printf 'sfm_main_map_min_registration_ratio=%q\n' "$SFM_MAIN_MAP_MIN_REGISTRATION_RATIO"
    printf 'sfm_fallback_min_registration_ratio=%q\n' "$SFM_FALLBACK_MIN_REGISTRATION_RATIO"
    printf 'sfm_fallback_max_missing_run=%q\n' "$SFM_FALLBACK_MAX_MISSING_RUN"
    printf 'worldmirror_alignment_max_target_index_distance=%q\n' "$WORLDMIRROR_ALIGNMENT_MAX_TARGET_INDEX_DISTANCE"
    printf 'worldmirror_alignment_ransac_threshold_ratio=%q\n' "$WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO"
    printf 'worldmirror_alignment_min_inliers=%q\n' "$WORLDMIRROR_ALIGNMENT_MIN_INLIERS"
    printf 'worldmirror_alignment_max_median_center_error_ratio=%q\n' "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO"
    printf 'worldmirror_alignment_max_median_rotation_error_degrees=%q\n' "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES"
    printf 'effective_training_steps=%q\n' "$EFFECTIVE_TRAINING_STEPS"
    printf 'quality_profile=%q\n' "${SCENE_QUALITY_PROFILE:-stage5}"
    printf 'dense_max_edge=%q\n' "$DENSE_MAX_EDGE"
    printf 'sfm_max_image_size=%q\n' "$SFM_MAX_IMAGE_SIZE"
    printf 'sfm_max_num_features=%q\n' "$SFM_MAX_NUM_FEATURES"
    printf 'sfm_fallback_camera=%q\n' "$SFM_FALLBACK_CAMERA"
    printf 'sfm_matching_method=%q\n' "$SFM_MATCHING_METHOD"
    printf 'dense_refine_stop=%q\n' "${WORLDMIRROR_DENSE_REFINE_STOP:-1000}"
    printf 'distributed_training_steps=%q\n' "$TRAIN_STEPS"
    printf 'batch_size_per_gpu=%q\n' "$GSPLAT_BATCH_SIZE"
    printf 'global_batch_size=%q\n' "$((GPU_COUNT * GSPLAT_BATCH_SIZE))"
    printf 'real_view_observations=%q\n' "$((TRAIN_STEPS * GPU_COUNT * GSPLAT_BATCH_SIZE))"
    printf 'sh_degree=%q\n' "$SH_DEGREE"
    printf 'hy_world_revision=%q\n' "$HY_WORLD_REVISION"
    printf 'worldmirror_refine_revision=%q\n' "$REFINE_REVISION"
    printf 'start_epoch=%q\n' "$START_EPOCH"
} > "$PROJECT_DIR/run.env"
fi

export PYTHONNOUSERSITE=1
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
# Peer-to-peer NCCL collectives hang on this eight-A100 host. Shared-memory
# collectives are the verified transport for distributed gsplat refinement.
export NCCL_P2P_DISABLE="${NCCL_P2P_DISABLE:-1}"
export HF_HOME="$CACHE_ROOT/huggingface"
export HUGGINGFACE_HUB_CACHE="$CACHE_ROOT/huggingface/hub"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export TMPDIR="$CACHE_ROOT/tmp"

if is_phase prepare; then
if [ "$INPUT_KIND" = images ]; then
    emit_event extracting_frames 0 "Using the supplied images without video decoding or frame extraction"
    PYTHONPATH="$WORLDMIRROR_REPO${PYTHONPATH:+:$PYTHONPATH}" \
        "$WORLDMIRROR_PYTHON" "$SCRIPT_DIR/prepare_scene_image_dataset.py" \
        --input-images "$MODEL_INPUT" \
        --worldmirror-dir "$WORLDMIRROR_INPUT_DIR" \
        --dense-dir "$DENSE_INPUT_DIR" \
        --manifest "$FRAME_MANIFEST" \
        --target-size "$TARGET_SIZE" \
        --dense-max-edge "$DENSE_MAX_EDGE" \
        --max-worldmirror-frames "$WORLDMIRROR_MAX_FRAMES" \
        2>&1 | tee "$LOG_DIR/01_prepare_frames.log"
else
emit_event extracting_frames 0 "Preparing native WorldMirror keyframes and the real 8 FPS frame set"
PYTHONPATH="$WORLDMIRROR_REPO${PYTHONPATH:+:$PYTHONPATH}" \
    "$WORLDMIRROR_PYTHON" "$SCRIPT_DIR/prepare_scene_hybrid_frames.py" \
    --input-video "$MODEL_INPUT" \
    --worldmirror-dir "$WORLDMIRROR_INPUT_DIR" \
    --dense-dir "$DENSE_INPUT_DIR" \
    --temp-root "$CACHE_ROOT/tmp/frames_$(basename "$PROJECT_DIR")" \
    --manifest "$FRAME_MANIFEST" \
    --target-size "$TARGET_SIZE" \
    --dense-max-edge "$DENSE_MAX_EDGE" \
    --min-worldmirror-frames "$WORLDMIRROR_MIN_FRAMES" \
    --max-worldmirror-frames "$WORLDMIRROR_MAX_FRAMES" \
    --dense-fps "$DENSE_FPS" \
    --dense-max-frames "$DENSE_MAX_FRAMES" \
    --clarity-window "$CLARITY_WINDOW" \
    --worldmirror-frame-multiple 1 \
    --worldmirror-aligned-max-frames "$WORLDMIRROR_MAX_FRAMES" \
    2>&1 | tee "$LOG_DIR/01_prepare_frames.log"
fi
emit_event extracting_frames 100 "All input frames are ready"

emit_event extracting_frames 100 "Selecting a bounded main-map frame set by motion and sharpness"
"$WORLDMIRROR_PYTHON" -u "$SCRIPT_DIR/select_sfm_keyframes.py" \
    --input-dir "$DENSE_INPUT_DIR" \
    --output-dir "$SFM_KEYFRAME_DIR" \
    --manifest "$SFM_KEYFRAME_MANIFEST" \
    --metrics-csv "$SFM_KEYFRAME_METRICS" \
    --order-manifest "$FRAME_MANIFEST" \
    --required-manifest "$FRAME_MANIFEST" \
    --analysis-fps "$DENSE_FPS" \
    --min-output-fps "$SFM_MAIN_MAP_MIN_OUTPUT_FPS" \
    --target-motion-ratio 0.012 \
    --min-track-ratio 0.35 \
    --min-inliers 40 \
    --min-frames "$SFM_MAIN_MAP_MIN_FRAMES" \
    --max-frames "$SFM_MAIN_MAP_MAX_FRAMES" \
    2>&1 | tee "$LOG_DIR/01_sfm_keyframes.log"
if [ "$RUN_PHASE" = prepare ]; then
    printf '%s\n' "$INPUT_VIDEO" "$START_EPOCH" > "$PROJECT_DIR/stage4.prepared"
fi
fi

if is_phase worldmirror; then
emit_event reconstructing 0 "Running a single full native WorldMirror reconstruction in BF16"
(
    cd "$WORLDMIRROR_REPO"
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$WORLDMIRROR_GPUS"
    export PYTHONPATH="$WORLDMIRROR_REPO${PYTHONPATH:+:$PYTHONPATH}"
    WORLDMIRROR_COMMAND=(
        "$WORLDMIRROR_PYTHON"
        -m hyworld2.worldrecon.pipeline
    )
    if [ "$RUN_PHASE" = worldmirror ]; then
        if [ "$PIPELINE_VARIANT" != stage5 ]; then
            export NCCL_CUMEM_ENABLE=0 NCCL_IB_DISABLE=1 OMP_NUM_THREADS=4
            WORLDMIRROR_COMMAND=(
                "$WORLDMIRROR_PYTHON" -m torch.distributed.run
                --standalone --nproc_per_node=2
                "$SCRIPT_DIR/run_worldmirror_stream_gather.py" --use_fsdp
            )
        fi
    fi
    WORLDMIRROR_COMMAND+=(
        --input_path "$WORLDMIRROR_INPUT_DIR"
        --strict_output_path "$WORLDMIRROR_DIR"
        --pretrained_model_name_or_path "$WORLDMIRROR_MODEL_ROOT"
        --subfolder HY-WorldMirror-2.0
        --target_size "$TARGET_SIZE"
        --video_min_frames "$WORLDMIRROR_MIN_FRAMES"
        --video_max_frames "$WORLDMIRROR_MAX_FRAMES"
        --compress_gs_max_points "$WORLDMIRROR_MAX_GAUSSIANS"
        --save_colmap
        --enable_bf16
        --no_interactive
    )
    "${WORLDMIRROR_COMMAND[@]}"
) 2>&1 | tee "$LOG_DIR/02_worldmirror_native.log"
for required in \
    "$WORLDMIRROR_DIR/gaussians.ply" \
    "$WORLDMIRROR_DIR/sparse/0/cameras.bin" \
    "$WORLDMIRROR_DIR/sparse/0/images.bin"; do
    if [ ! -s "$required" ]; then
        echo "WorldMirror output is incomplete: $required" >&2
        exit 4
    fi
done
emit_event reconstructing 45 "Initial native WorldMirror model is ready"
fi

if [ "$RUN_PHASE" = all ] || [ "$RUN_PHASE" = features ] || \
   [ "$RUN_PHASE" = matching ] || [ "$RUN_PHASE" = mapping ]; then
REGISTRATION_PHASE=all
if [ "$RUN_PHASE" != all ]; then REGISTRATION_PHASE="$RUN_PHASE"; fi
emit_event colmap 0 "Validating the fixed WorldMirror seed and running bounded SfM"
set +e
(
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$SFM_VISIBLE_GPUS"
    export OMP_NUM_THREADS="$SFM_LOOP_DETECTION_NUM_THREADS"
    export OPENBLAS_NUM_THREADS=1
    export MKL_NUM_THREADS=1
    LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/register_scene_frames.py" \
        --image-path "$DENSE_INPUT_DIR" \
        --manifest "$FRAME_MANIFEST" \
        --worldmirror-sparse "$WORLDMIRROR_DIR/sparse/0" \
        --worldmirror-gaussians "$WORLDMIRROR_DIR/gaussians.ply" \
        --keyframe-manifest "$SFM_KEYFRAME_MANIFEST" \
        --colmap "$COLMAP42_BIN" \
        --main-map-max-images "$SFM_MAIN_MAP_MAX_FRAMES" \
        --main-map-min-registration-ratio "$SFM_MAIN_MAP_MIN_REGISTRATION_RATIO" \
        --min-active-seed-ratio 0.5 \
        --work-dir "$REGISTRATION_DIR" \
        --dataset-dir "$DATASET_DIR" \
        --gpu-index "$SFM_LOCAL_GPUS" \
        --sfm-max-image-size "$SFM_MAX_IMAGE_SIZE" \
        --sfm-max-features "$SFM_MAX_NUM_FEATURES" \
        --mask-path "$PROJECT_DIR/frames/masks" \
        --ba-gpu-index 0 \
        --phase "$REGISTRATION_PHASE" \
        --matching-method "$SFM_MATCHING_METHOD" \
        --vocab-tree-path "$SFM_VOCAB_TREE_PATH" \
        --sequential-overlap 30 \
        --loop-detection-period 10 \
        --loop-detection-num-images 50 \
        --loop-detection-min-index-distance 30 \
        --loop-detection-num-threads "$SFM_LOOP_DETECTION_NUM_THREADS" \
        --min-extra-registered "$MIN_EXTRA_REGISTERED"
) 2>&1 | tee "$LOG_DIR/03_register_real_frames.log"
REGISTRATION_STATUS="${PIPESTATUS[0]}"
set -e
if [ "$RUN_PHASE" = features ] || [ "$RUN_PHASE" = matching ]; then
    exit "$REGISTRATION_STATUS"
fi

ACTIVE_DATASET_DIR="$DATASET_DIR"
TRAINING_INIT_TYPE="ffgs"
TRAINER_ENTRYPOINT="simple_trainer_worldmirror.py"
if [ "$REGISTRATION_STATUS" -eq 42 ]; then
    emit_event colmap 35 "The fixed seed is poorly connected. Running two-level SfM and aligning WorldMirror as a whole."
    if [ ! -s "$REGISTRATION_DIR/fallback_request.json" ]; then
        echo "Registration requested fallback without a fallback report" >&2
        exit 4
    fi
    mkdir -p "$FALLBACK_SFM_DIR"
    ln -s "$DENSE_INPUT_DIR" "$FALLBACK_SFM_DIR/input"
    (
        export CUDA_DEVICE_ORDER=PCI_BUS_ID
        export CUDA_VISIBLE_DEVICES="$SFM_VISIBLE_GPUS"
        export OMP_NUM_THREADS="$SFM_LOOP_DETECTION_NUM_THREADS"
        export OPENBLAS_NUM_THREADS=1
        export MKL_NUM_THREADS=1
        LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
        "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/run_colmap42_two_level.py" \
            --source-path "$FALLBACK_SFM_DIR" \
            --keyframe-manifest "$SFM_KEYFRAME_MANIFEST" \
            --image-order-manifest "$FRAME_MANIFEST" \
            --reuse-database "$REGISTRATION_DIR/database.db" \
            --reuse-cache-manifest "$REGISTRATION_DIR/feature-cache.json" \
            --colmap "$COLMAP42_BIN" \
            --camera "$SFM_FALLBACK_CAMERA" \
            --sfm-max-image-size "$SFM_MAX_IMAGE_SIZE" \
            --sfm-max-features "$SFM_MAX_NUM_FEATURES" \
            --mask-path "$PROJECT_DIR/frames/masks" \
            --matching-method "$SFM_MATCHING_METHOD" \
            --gpu-index 0 \
            --ba-gpu-index 0 \
            --vocab-tree-path "$SFM_VOCAB_TREE_PATH" \
            --sequential-overlap 30 \
            --loop-detection-period 10 \
            --loop-detection-num-images 50 \
            --loop-detection-min-index-distance 30 \
            --loop-detection-num-threads "$SFM_LOOP_DETECTION_NUM_THREADS" \
            --recovery-min-registration-ratio "$SFM_MAIN_MAP_MIN_REGISTRATION_RATIO" \
            --recovery-max-images "$SFM_MAIN_MAP_MAX_FRAMES"
    ) 2>&1 | tee "$LOG_DIR/03_fallback_two_level_sfm.log"

    emit_event colmap 85 "Robustly aligning the full WorldMirror model to the SfM coordinate system"
    set +e
    LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
        "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/align_worldmirror_gaussians.py" \
            --worldmirror-sparse "$WORLDMIRROR_DIR/sparse/0" \
            --worldmirror-manifest "$FRAME_MANIFEST" \
            --worldmirror-gaussians "$WORLDMIRROR_DIR/gaussians.ply" \
            --target-sparse "$FALLBACK_SFM_DIR/sparse/0" \
            --output-gaussians "$FALLBACK_SFM_DIR/gaussians.ply" \
            --report "$FALLBACK_ALIGNMENT_REPORT" \
            --target-fps "$DENSE_FPS" \
            --max-target-index-distance "$WORLDMIRROR_ALIGNMENT_MAX_TARGET_INDEX_DISTANCE" \
            --inlier-threshold-ratio "$WORLDMIRROR_ALIGNMENT_RANSAC_THRESHOLD_RATIO" \
            --min-inliers "$WORLDMIRROR_ALIGNMENT_MIN_INLIERS" \
            --max-median-center-error-ratio "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_CENTER_ERROR_RATIO" \
            --max-median-rotation-error-degrees "$WORLDMIRROR_ALIGNMENT_MAX_MEDIAN_ROTATION_ERROR_DEGREES" \
        2>&1 | tee "$LOG_DIR/03_fallback_worldmirror_alignment.log"
    ALIGNMENT_STATUS="${PIPESTATUS[0]}"
    set -e

    COMPOSE_ALIGNMENT_ARGS=(
        --alignment-log "$LOG_DIR/03_fallback_worldmirror_alignment.log"
    )
    if [ "$ALIGNMENT_STATUS" -eq 0 ]; then
        COMPOSE_ALIGNMENT_ARGS+=(--alignment-report "$FALLBACK_ALIGNMENT_REPORT")
    else
        # A long feed-forward trajectory may contain nonlinear scale/pose
        # drift and therefore cannot always be related to metric SfM by one
        # global Sim(3). Never weaken the geometric gate or train on a warped
        # prior. The report composer will choose complete SfM when available,
        # otherwise it preserves the coherent native WorldMirror scene.
        emit_event colmap 92 "WorldMirror failed global alignment. Checking SfM coverage."
    fi

    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/compose_stage2_fallback_report.py" \
        --fallback-request "$REGISTRATION_DIR/fallback_request.json" \
        --sfm-manifest "$FALLBACK_SFM_DIR/colmap42_two_level_manifest.json" \
        "${COMPOSE_ALIGNMENT_ARGS[@]}" \
        --min-sfm-registration-ratio "$SFM_FALLBACK_MIN_REGISTRATION_RATIO" \
        --max-sfm-missing-run "$SFM_FALLBACK_MAX_MISSING_RUN" \
        --output "$REGISTRATION_DIR/registration.json" \
        2>&1 | tee "$LOG_DIR/03_fallback_report.log"

    mapfile -t FALLBACK_TRAINING_SELECTION < <(
        "$COLMAP42_PYTHON" - "$REGISTRATION_DIR/registration.json" <<'PY'
import json
import sys

report = json.load(open(sys.argv[1], encoding="utf-8"))
print(report["training_initialization"])
print(report["training_dataset"])
PY
    )
    TRAINING_INIT_TYPE="${FALLBACK_TRAINING_SELECTION[0]}"
    case "${FALLBACK_TRAINING_SELECTION[1]}" in
        independent-two-level-sfm)
            ACTIVE_DATASET_DIR="$FALLBACK_SFM_DIR"
            if [ "$TRAINING_INIT_TYPE" = "sfm" ]; then
                TRAINER_ENTRYPOINT="simple_trainer.py"
                emit_event colmap 96 "SfM coverage is complete. Initializing from real sparse points."
            else
                TRAINER_ENTRYPOINT="simple_trainer_worldmirror.py"
                emit_event colmap 96 "The full WorldMirror model is aligned to the high-coverage SfM reconstruction"
            fi
            ;;
        native-worldmirror)
            mkdir -p "$NATIVE_WORLDMIRROR_DATASET/sparse"
            ln -s "$DENSE_INPUT_DIR" "$NATIVE_WORLDMIRROR_DATASET/images"
            ln -s "$REGISTRATION_DIR/seed" \
                "$NATIVE_WORLDMIRROR_DATASET/sparse/0"
            ln -s "$WORLDMIRROR_DIR/gaussians.ply" \
                "$NATIVE_WORLDMIRROR_DATASET/gaussians.ply"
            ACTIVE_DATASET_DIR="$NATIVE_WORLDMIRROR_DATASET"
            TRAINING_INIT_TYPE="ffgs"
            TRAINER_ENTRYPOINT="simple_trainer_worldmirror.py"
            emit_event colmap 96 "SfM has long gaps. Keeping the native WorldMirror scene."
            ;;
        *)
            echo "Unknown adaptive training dataset: ${FALLBACK_TRAINING_SELECTION[1]}" >&2
            exit 4
            ;;
    esac
elif [ "$REGISTRATION_STATUS" -ne 0 ]; then
    echo "WorldMirror seed registration failed with status $REGISTRATION_STATUS" >&2
    exit "$REGISTRATION_STATUS"
fi
printf 'active_dataset_dir=%q\n' "$ACTIVE_DATASET_DIR" >> "$PROJECT_DIR/run.env"
printf 'training_init_type=%q\n' "$TRAINING_INIT_TYPE" >> "$PROJECT_DIR/run.env"
printf 'trainer_entrypoint=%q\n' "$TRAINER_ENTRYPOINT" >> "$PROJECT_DIR/run.env"
emit_event colmap 100 "All usable real frames and geometrically verified training inputs are ready"
if [ "$RUN_PHASE" = mapping ]; then
    {
        printf 'ACTIVE_DATASET_DIR=%q\n' "$ACTIVE_DATASET_DIR"
        printf 'TRAINING_INIT_TYPE=%q\n' "$TRAINING_INIT_TYPE"
        printf 'TRAINER_ENTRYPOINT=%q\n' "$TRAINER_ENTRYPOINT"
    } > "$PROJECT_DIR/stage4.training.env"
fi
fi

if [ "$RUN_PHASE" = training ] || [ "$RUN_PHASE" = merge ] || [ "$RUN_PHASE" = render ]; then
    if [ ! -s "$PROJECT_DIR/stage4.training.env" ]; then
        echo "Missing completed mapping selection" >&2; exit 4
    fi
    source "$PROJECT_DIR/stage4.training.env"
    START_EPOCH="$(sed -n '2p' "$PROJECT_DIR/stage4.prepared")"
fi

TRAINER_ROOT="$REFINE_REPO/submodules/gsplat/examples"
TRAINER_QUALITY_ARGS=()
if [ "${TRAINING_INIT_TYPE:-}" = ffgs ] && [ -n "${WORLDMIRROR_DENSE_REFINE_STOP:-}" ]; then
    TRAINER_QUALITY_ARGS+=(--strategy.refine-stop-iter "$WORLDMIRROR_DENSE_REFINE_STOP")
fi
if is_phase training; then
emit_event training 0 "Refining with gsplat on multiple GPUs using real frames"
(
    cd "$TRAINER_ROOT"
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$GPUS"
    export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
    export PATH="$CUDA_HOME/bin:$PATH"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
    export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
    export OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
    export PYTHONUNBUFFERED=1
    export NCCL_CUMEM_ENABLE=0
    export NCCL_P2P_DISABLE=1
    export NCCL_IB_DISABLE=1
    export TORCH_NCCL_ASYNC_ERROR_HANDLING=1
    "$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default \
        --data-dir "$ACTIVE_DATASET_DIR" \
        --data-factor 1 \
        --batch-size "$GSPLAT_BATCH_SIZE" \
        --result-dir "$REFINE_DIR" \
        --test-every 8 \
        --max-steps "$TRAIN_STEPS" \
        --eval-steps "$TRAIN_STEPS" \
        --save-steps "$TRAIN_STEPS" \
        --ply-steps "$TRAIN_STEPS" \
        --init-type "$TRAINING_INIT_TYPE" \
        --sh-degree "$SH_DEGREE" \
        --sh-degree-interval "$SH_DEGREE_INTERVAL" \
        --strategy.prune-opa "$GSPLAT_PRUNE_OPA" \
        "${TRAINER_QUALITY_ARGS[@]}" \
        --packed \
        --disable-viewer \
        --disable-video \
        --no-save-ply
) 2>&1 | tee "$LOG_DIR/04_gsplat_multigpu.log"
fi
if [ "$RUN_PHASE" = all ] || [ "$RUN_PHASE" = training ] || \
   [ "$RUN_PHASE" = merge ] || [ "$RUN_PHASE" = render ]; then
CHECKPOINTS=()
for ((rank = 0; rank < GPU_COUNT; rank++)); do
    checkpoint="$REFINE_DIR/ckpts/ckpt_${FINAL_STEP}_rank${rank}.pt"
    if [ ! -s "$checkpoint" ]; then
        echo "Missing distributed checkpoint shard: $checkpoint" >&2
        exit 5
    fi
    CHECKPOINTS+=("$checkpoint")
done
fi

if is_phase merge; then
emit_event training 90 "Multi-GPU training is complete. Merging per-GPU Gaussian shards."

"$REFINE_PYTHON" "$SCRIPT_DIR/merge_distributed_gsplat.py" \
    --checkpoint-dir "$REFINE_DIR/ckpts" \
    --step "$FINAL_STEP" \
    --output-checkpoint "$RESULT_DIR/checkpoint.pt" \
    --output-ply "$RESULT_DIR/model.ply" \
    2>&1 | tee "$LOG_DIR/05_merge_splats.log"
fi

if is_phase render; then
emit_event training 96 "Evaluating the full model on held-out real views"
(
    cd "$TRAINER_ROOT"
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$RENDER_GPU"
    export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
    export PATH="$CUDA_HOME/bin:$PATH"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
    export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
    "$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default \
        --data-dir "$ACTIVE_DATASET_DIR" \
        --data-factor 1 \
        --result-dir "$FULL_EVAL_DIR" \
        --test-every 8 \
        --ckpt "${CHECKPOINTS[@]}" \
        --init-type "$TRAINING_INIT_TYPE" \
        --sh-degree "$SH_DEGREE" \
        --packed --disable-viewer --disable-video
) 2>&1 | tee "$LOG_DIR/06_full_eval.log"

emit_event training 98 "Rendering a preview along the full registered camera trajectory"
RENDER_COMMAND=(
    "$REFINE_PYTHON" "$SCRIPT_DIR/render_distributed_gsplat_video.py"
    --data-dir "$ACTIVE_DATASET_DIR"
    --output "$RESULT_DIR/trajectory_color.mp4"
    --fps 8
)
if [ "$TRAINING_INIT_TYPE" = "sfm" ]; then
    RENDER_COMMAND+=(--normalize-world-space)
fi
for checkpoint in "${CHECKPOINTS[@]}"; do
    RENDER_COMMAND+=(--checkpoint "$checkpoint")
done
(
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$RENDER_GPU"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    "${RENDER_COMMAND[@]}"
) 2>&1 | tee "$LOG_DIR/07_preview.log"
emit_event training 100 "The full 3DGS model, evaluation, and preview are ready"

END_EPOCH="$(date +%s)"
{
    printf 'end_epoch=%q\n' "$END_EPOCH"
    printf 'wall_seconds=%q\n' "$((END_EPOCH - START_EPOCH))"
} >> "$PROJECT_DIR/run.env"

"$REFINE_PYTHON" "$SCRIPT_DIR/summarize_scene_hybrid.py" \
    --project-dir "$PROJECT_DIR" \
    --frame-manifest "$FRAME_MANIFEST" \
    --registration-report "$REGISTRATION_DIR/registration.json" \
    --model "$RESULT_DIR/model.ply" \
    --gpu-count "$GPU_COUNT" \
    --batch-size "$GSPLAT_BATCH_SIZE" \
    --training-steps "$TRAIN_STEPS" \
    --effective-training-steps "$EFFECTIVE_TRAINING_STEPS" \
    --validation-stats "$FULL_EVAL_DIR/stats/val_step${FINAL_STEP}.json" \
    --preview "$RESULT_DIR/trajectory_color.mp4" \
    --started-at "$START_EPOCH"
emit_event exporting 100 "Hybrid-scene experiment results are published"

printf '\nCompleted.\nModel: %s\nSummary: %s\n' \
    "$RESULT_DIR/model.ply" "$PROJECT_DIR/summary.json"
fi
