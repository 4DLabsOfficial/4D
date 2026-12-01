#!/usr/bin/env bash
set -Eeuo pipefail

# Deployable accuracy-first scene reconstruction:
#   1. split the complete capture into continuous WorldMirror primary/recovery chunks;
#   2. run all WorldMirror candidates on a dedicated GPU pool while COLMAP runs;
#   3. build a 300-400-view COLMAP main map, register all remaining 8 FPS views,
#      re-triangulate, and run one verified CUDA+cuDSS Ceres bundle adjustment;
#   4. align only geometrically verified chunks and skip unobservable transitions;
#   5. merge a bounded dense prior and run the full 10K gsplat optimization at SH3;
#   6. publish the merged PLY, checkpoint, validation and real-camera preview.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

if [ "$#" -ne 2 ]; then
    echo "Usage: GPU=0 GPUS=0,1,2,3,4,5,6,7 FPS=8 ITERATIONS=10000 $0 INPUT_VIDEO PROJECT_DIR" >&2
    exit 1
fi

INPUT_VIDEO="$(realpath -- "$1")"
PROJECT_DIR="$(realpath -m -- "$2")"
DATA_ROOT="${DATA_ROOT:-/data/axzt}"
STORAGE_ROOT="${STORAGE_ROOT:-/data1/axzt}"
GPUS="${GPUS:-0,1,2,3}"
GSPLAT_BATCH_SIZE="${GSPLAT_BATCH_SIZE:-2}"
SFM_GPUS="${SFM_GPUS:-0,1,2,3}"
WORLDMIRROR_GPUS="${WORLDMIRROR_GPUS:-4,5,7}"
WORKER_GPU_POOL="${WORKER_GPU_POOL:-0}"
FPS="${FPS:-8}"
ITERATIONS="${ITERATIONS:-10000}"
ROTATION="${ROTATION:-auto}"
TARGET_SIZE="${TARGET_SIZE:-952}"
WORLDMIRROR_SAMPLE_FPS="${WORLDMIRROR_SAMPLE_FPS:-1}"
WORLDMIRROR_CHUNK_FRAMES="${WORLDMIRROR_CHUNK_FRAMES:-16}"
WORLDMIRROR_OVERLAP_FRAMES="${WORLDMIRROR_OVERLAP_FRAMES:-4}"
WORLDMIRROR_MAX_GAUSSIANS="${WORLDMIRROR_MAX_GAUSSIANS:-6000000}"
SH_DEGREE="${SH_DEGREE:-3}"
SH_DEGREE_INTERVAL="${SH_DEGREE_INTERVAL:-1000}"
GSPLAT_PRUNE_OPA="${GSPLAT_PRUNE_OPA:-0.005}"
FORCE_SFM_INITIALIZATION="${FORCE_SFM_INITIALIZATION:-0}"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"
SFM_LOOP_DETECTION_NUM_THREADS="${SFM_LOOP_DETECTION_NUM_THREADS:-8}"
SFM_BA_BACKEND="${SFM_BA_BACKEND:-gpu-ceres}"
SFM_BA_GPU_INDEX="${SFM_BA_GPU_INDEX:-0}"
SFM_VOCAB_TREE_PATH="${SFM_VOCAB_TREE_PATH:-$STORAGE_ROOT/models/COLMAP/$COLMAP_VOCAB_TREE_FILENAME}"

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
CACHE_ROOT="${SCENE_ACCURACY_CACHE_ROOT:-$STORAGE_ROOT/.cache/scene-accuracy}"
SCENE_GPU_LOCK_FILE="${SCENE_GPU_LOCK_FILE:-$STORAGE_ROOT/3dgs_app/locks/scene-accuracy.lock}"

INPUT_DIR="$PROJECT_DIR/input"
MODEL_INPUT="$INPUT_DIR/video.mp4"
FRAME_ROOT="$PROJECT_DIR/frames"
WORLDMIRROR_INPUT_DIR="$FRAME_ROOT/worldmirror_chunks"
WORLDMIRROR_MANIFEST="$FRAME_ROOT/worldmirror_chunks.json"
WORLDMIRROR_DIR="$PROJECT_DIR/worldmirror_chunks"
ALIGNED_DIR="$PROJECT_DIR/aligned_chunks"
ALIGNMENT_REPORT="$ALIGNED_DIR/alignment_summary.json"
WORLDMIRROR_FALLBACK_INPUT_DIR="$FRAME_ROOT/worldmirror_fallback"
WORLDMIRROR_FALLBACK_ALL_MANIFEST="$FRAME_ROOT/worldmirror_fallback_all.json"
WORLDMIRROR_FALLBACK_MANIFEST="$FRAME_ROOT/worldmirror_fallback_selected.json"
WORLDMIRROR_FALLBACK_DIR="$PROJECT_DIR/worldmirror_fallback"
ALIGNED_FALLBACK_DIR="$PROJECT_DIR/aligned_fallback"
FALLBACK_ALIGNMENT_REPORT="$ALIGNED_FALLBACK_DIR/alignment_summary.json"
MERGE_REPORT="$PROJECT_DIR/gaussian_merge.json"
COLMAP_DATASET="$PROJECT_DIR/colmap"
SFM_KEYFRAME_DIR="$FRAME_ROOT/sfm_keyframes"
SFM_KEYFRAME_MANIFEST="$FRAME_ROOT/sfm_keyframes.json"
SFM_KEYFRAME_METRICS="$FRAME_ROOT/sfm_keyframes.csv"
DATASET_DIR="$PROJECT_DIR/dataset"
REFINE_DIR="$PROJECT_DIR/refined"
FULL_EVAL_DIR="$PROJECT_DIR/full-eval"
RESULT_DIR="$PROJECT_DIR/results"
LOG_DIR="$PROJECT_DIR/logs"
FINAL_STEP=$((ITERATIONS - 1))
START_EPOCH="$(date +%s)"

emit_event() {
    local stage="$1"
    local progress="$2"
    local message="$3"
    printf '@@GSPLAT_EVENT\t%s\t%s\t%s\n' "$stage" "$progress" "$message"
}

case "$PROJECT_DIR" in
    /data/*|/data1/*) ;;
    *) echo "PROJECT_DIR must be located below /data or /data1: $PROJECT_DIR" >&2; exit 2 ;;
esac
case "$SCENE_GPU_LOCK_FILE" in
    /data/*|/data1/*) ;;
    *) echo "SCENE_GPU_LOCK_FILE must be located below /data or /data1" >&2; exit 2 ;;
esac
case "$ROTATION" in
    auto|0|90|180|270) ;;
    *) echo "ROTATION must be one of auto, 0, 90, 180, 270; got: $ROTATION" >&2; exit 2 ;;
esac
if [ "$FPS" != "8" ] || [ "$ITERATIONS" != "10000" ]; then
    echo "The validated scene profile requires FPS=8 and ITERATIONS=10000" >&2
    exit 2
fi
if [ "$FORCE_SFM_INITIALIZATION" != "0" ] && [ "$FORCE_SFM_INITIALIZATION" != "1" ]; then
    echo "FORCE_SFM_INITIALIZATION must be 0 or 1; got: $FORCE_SFM_INITIALIZATION" >&2
    exit 2
fi
if [ "$TARGET_SIZE" != "952" ] || [ "$WORLDMIRROR_SAMPLE_FPS" != "1" ] || \
   [ "$WORLDMIRROR_CHUNK_FRAMES" != "16" ] || \
   [ "$WORLDMIRROR_OVERLAP_FRAMES" != "4" ] || \
   [ "$WORLDMIRROR_MAX_GAUSSIANS" != "6000000" ] || [ "$SH_DEGREE" != "3" ]; then
    echo "The validated scene profile requires target=952, 1 FPS 16-frame chunks with 4-frame overlap, a 6M prior, and SH3" >&2
    exit 2
fi
if [ ! -f "$INPUT_VIDEO" ]; then
    echo "Input video not found: $INPUT_VIDEO" >&2
    exit 2
fi
for path in "$INPUT_DIR" "$FRAME_ROOT" "$WORLDMIRROR_DIR" "$ALIGNED_DIR" \
    "$COLMAP_DATASET" "$DATASET_DIR" "$REFINE_DIR" "$FULL_EVAL_DIR" \
    "$RESULT_DIR"; do
    if [ -e "$path" ]; then
        echo "Refusing to overwrite an existing scene pipeline path: $path" >&2
        exit 3
    fi
done

IFS=',' read -r -a GPU_IDS <<< "$GPUS"
GPU_COUNT="${#GPU_IDS[@]}"
if [ "$GPU_COUNT" -lt 1 ] || [ "$GPU_COUNT" -gt 8 ]; then
    echo "The scene pipeline requires between one and eight GPUs; got: $GPUS" >&2
    exit 2
fi
if ! [[ "$GSPLAT_BATCH_SIZE" =~ ^[1-9][0-9]*$ ]]; then
    echo "GSPLAT_BATCH_SIZE must be a positive integer: $GSPLAT_BATCH_SIZE" >&2
    exit 2
fi
GLOBAL_BATCH_SIZE=$((GPU_COUNT * GSPLAT_BATCH_SIZE))
if [ "$SFM_BA_BACKEND" != "gpu-ceres" ]; then
    echo "The two-level SfM profile requires GPU Ceres bundle adjustment" >&2
    exit 2
fi
declare -A SEEN_GPUS=()
IFS=',' read -r -a WORKER_GPU_IDS <<< "$WORKER_GPU_POOL"
if [ "${#WORKER_GPU_IDS[@]}" -ne 1 ]; then
    echo "The scene profile requires exactly one serial queue worker" >&2
    exit 2
fi
for gpu_id in "${GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${SEEN_GPUS[$gpu_id]:-}" ]; then
        echo "Scene GPU IDs must be unique integers from 0 through 7: $GPUS" >&2
        exit 2
    fi
    SEEN_GPUS[$gpu_id]=1
done
IFS=',' read -r -a SFM_GPU_IDS <<< "$SFM_GPUS"
IFS=',' read -r -a WORLDMIRROR_GPU_IDS <<< "$WORLDMIRROR_GPUS"
if [ "${#SFM_GPU_IDS[@]}" -lt 1 ] || [ "${#WORLDMIRROR_GPU_IDS[@]}" -lt 1 ]; then
    echo "SFM_GPUS and WORLDMIRROR_GPUS must both contain at least one GPU" >&2
    exit 2
fi
declare -A SFM_SEEN=()
for gpu_id in "${SFM_GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${SFM_SEEN[$gpu_id]:-}" ]; then
        echo "SFM_GPUS must contain unique integers from 0 through 7: $SFM_GPUS" >&2
        exit 2
    fi
    SFM_SEEN[$gpu_id]=1
done
declare -A WORLDMIRROR_SEEN=()
for gpu_id in "${WORLDMIRROR_GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${WORLDMIRROR_SEEN[$gpu_id]:-}" ]; then
        echo "WORLDMIRROR_GPUS must contain unique integers from 0 through 7: $WORLDMIRROR_GPUS" >&2
        exit 2
    fi
    if [ -n "${SFM_SEEN[$gpu_id]:-}" ]; then
        echo "SFM_GPUS and WORLDMIRROR_GPUS must be disjoint" >&2
        exit 2
    fi
    WORLDMIRROR_SEEN[$gpu_id]=1
done
SFM_GPU_COUNT="${#SFM_GPU_IDS[@]}"
if ! [[ "$SFM_BA_GPU_INDEX" =~ ^[0-9]+$ ]] || [ "$SFM_BA_GPU_INDEX" -ge "$SFM_GPU_COUNT" ]; then
    echo "SFM_BA_GPU_INDEX must address a CUDA-visible SfM GPU: $SFM_BA_GPU_INDEX" >&2
    exit 2
fi
LOCAL_SFM_GPU_INDICES="$(seq -s, 0 "$((SFM_GPU_COUNT - 1))")"
if [ -z "${SEEN_GPUS[${WORKER_GPU_IDS[0]}]:-}" ]; then
    echo "The queue worker GPU must belong to the scene GPU pool" >&2
    exit 2
fi

for executable in "$WORLDMIRROR_PYTHON" "$COLMAP42_PYTHON" "$COLMAP42_BIN" "$REFINE_PYTHON"; do
    if [ ! -x "$executable" ]; then
        echo "Required Python environment is unavailable: $executable" >&2
        exit 2
    fi
done
for required in \
    "$WORLDMIRROR_REPO/hyworld2/worldrecon/pipeline.py" \
    "$WORLDMIRROR_MODEL_ROOT/HY-WorldMirror-2.0/model.safetensors" \
    "$REFINE_REPO/submodules/gsplat/examples/simple_trainer_worldmirror.py" \
    "$REFINE_REPO/submodules/gsplat/examples/simple_trainer.py" \
    "$PYCOLMAP2_ROOT/pycolmap2/__init__.py" \
    "$SFM_VOCAB_TREE_PATH" \
    "$SCRIPT_DIR/prepare_worldmirror_chunks.py" \
    "$SCRIPT_DIR/prepare_worldmirror_fallback_chunks.py" \
    "$SCRIPT_DIR/select_worldmirror_fallback_candidates.py" \
    "$SCRIPT_DIR/run_worldmirror_chunks.py" \
    "$SCRIPT_DIR/select_sfm_keyframes.py" \
    "$SCRIPT_DIR/run_colmap42_two_level.py" \
    "$SCRIPT_DIR/verify_colmap42_cudss.py" \
    "$SCRIPT_DIR/align_worldmirror_chunks.py" \
    "$SCRIPT_DIR/merge_gaussian_chunks.py" \
    "$SCRIPT_DIR/merge_distributed_gsplat.py" \
    "$SCRIPT_DIR/render_distributed_gsplat_video.py"; do
    if [ ! -f "$required" ]; then
        echo "Required dependency is unavailable: $required" >&2
        exit 2
    fi
done
if ! command -v flock >/dev/null 2>&1; then
    echo "flock is required for exclusive access to the scene GPU pool" >&2
    exit 2
fi

HY_WORLD_REVISION="$(git -C "$WORLDMIRROR_REPO" rev-parse HEAD)"
REFINE_REVISION="$(git -C "$REFINE_REPO" rev-parse HEAD)"
if [ "$HY_WORLD_REVISION" != "$HY_WORLD_COMMIT" ]; then
    echo "HY-World revision mismatch: expected $HY_WORLD_COMMIT, got $HY_WORLD_REVISION" >&2
    exit 2
fi
if [ "$REFINE_REVISION" != "$WORLDMIRROR_REFINE_COMMIT" ]; then
    echo "WorldMirror refinement revision mismatch: expected $WORLDMIRROR_REFINE_COMMIT, got $REFINE_REVISION" >&2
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
PYCOLMAP42_INFO="$(LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" "$COLMAP42_PYTHON" - <<'PY'
import pycolmap
print(f"{pycolmap.__version__} {int(pycolmap.has_cuda)}")
PY
)"
if [ "$PYCOLMAP42_INFO" != "$PYCOLMAP_VERSION 1" ]; then
    echo "PyCOLMAP mismatch: expected CUDA $PYCOLMAP_VERSION, got: $PYCOLMAP42_INFO" >&2
    exit 2
fi
LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/verify_colmap42_cudss.py" \
    --colmap "$COLMAP42_BIN" \
    --toolchain-root "$COLMAP42_CUDSS_ROOT"

mkdir -p \
    "$INPUT_DIR" "$WORLDMIRROR_INPUT_DIR" "$COLMAP_DATASET/input" "$LOG_DIR" \
    "$CACHE_ROOT/huggingface" "$CACHE_ROOT/torch_extensions" "$CACHE_ROOT/tmp" \
    "$CACHE_ROOT/cuda" "$(dirname -- "$SCENE_GPU_LOCK_FILE")"

if [ "$ROTATION" = "auto" ]; then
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

sha256sum "$INPUT_VIDEO" > "$PROJECT_DIR/input_video.sha256"
{
    printf 'algorithm=%q\n' "worldmirror2-chunks-colmap42-sequential-loop-sim3-gsplat-default-sh3-multigpu"
    printf 'input_video=%q\n' "$INPUT_VIDEO"
    printf 'project_dir=%q\n' "$PROJECT_DIR"
    printf 'gpus=%q\n' "$GPUS"
    printf 'gpu_count=%q\n' "$GPU_COUNT"
    printf 'batch_size_per_gpu=%q\n' "$GSPLAT_BATCH_SIZE"
    printf 'sfm_gpus=%q\n' "$SFM_GPUS"
    printf 'worldmirror_gpus=%q\n' "$WORLDMIRROR_GPUS"
    printf 'worker_gpu_pool=%q\n' "$WORKER_GPU_POOL"
    printf 'fps=8\n'
    printf 'iterations=10000\n'
    printf 'global_batch_size=%q\n' "$GLOBAL_BATCH_SIZE"
    printf 'real_view_observations=%q\n' "$((ITERATIONS * GLOBAL_BATCH_SIZE))"
    printf 'worldmirror_precision=%q\n' "bf16"
    printf 'worldmirror_sample_fps=%q\n' "$WORLDMIRROR_SAMPLE_FPS"
    printf 'worldmirror_chunk_frames=%q\n' "$WORLDMIRROR_CHUNK_FRAMES"
    printf 'worldmirror_overlap_frames=%q\n' "$WORLDMIRROR_OVERLAP_FRAMES"
    printf 'worldmirror_fallback_chunk_frames=8\n'
    printf 'worldmirror_fallback_overlap_frames=4\n'
    printf 'alignment_max_median_center_error_ratio=0.02\n'
    printf 'alignment_max_median_rotation_error_degrees=3.0\n'
    printf 'worldmirror_max_gaussians=%q\n' "$WORLDMIRROR_MAX_GAUSSIANS"
    printf 'worldmirror_target_size=952\n'
    printf 'sh_degree=3\n'
    printf 'sh_degree_interval=%q\n' "$SH_DEGREE_INTERVAL"
    printf 'gsplat_prune_opa=%q\n' "$GSPLAT_PRUNE_OPA"
    printf 'force_sfm_initialization=%q\n' "$FORCE_SFM_INITIALIZATION"
    printf 'gsplat_nccl_transport=%q\n' "shm-no-p2p-no-ib"
    printf 'rotation=%q\n' "$ROTATION"
    printf 'hy_world_revision=%q\n' "$HY_WORLD_REVISION"
    printf 'worldmirror_refine_revision=%q\n' "$REFINE_REVISION"
    printf 'pycolmap_version=%q\n' "$PYCOLMAP_VERSION"
    printf 'colmap42_cudss_root=%q\n' "$COLMAP42_CUDSS_ROOT"
    printf 'sfm_ba_runtime_verified=%q\n' "cuda-cudss"
    printf 'sfm_method=%q\n' "two-level-keyframes-register-triangulate-global-gpu-ba"
    printf 'sfm_main_map_min_frames=300\n'
    printf 'sfm_main_map_max_frames=400\n'
    printf 'sfm_matching=%q\n' "sequential-vocab-tree-loop"
    printf 'sfm_sequential_overlap=30\n'
    printf 'sfm_loop_detection_period=10\n'
    printf 'sfm_loop_detection_num_images=50\n'
    printf 'sfm_loop_detection_min_index_distance=30\n'
    printf 'sfm_recovery_min_registration_ratio=0.5\n'
    printf 'sfm_recovery_max_images=400\n'
    printf 'sfm_ba_backend=%q\n' "$SFM_BA_BACKEND"
    printf 'sfm_ba_gpu_index=%q\n' "$SFM_BA_GPU_INDEX"
    printf 'sfm_vocab_tree=%q\n' "$SFM_VOCAB_TREE_PATH"
    printf 'start_epoch=%q\n' "$START_EPOCH"
    printf 'git_revision=%q\n' "$(git -C "$REPO_ROOT" rev-parse HEAD)"
} > "$PROJECT_DIR/run.env"
emit_event probing_video 100 "Video input and high-quality scene configuration validated"

export PYTHONNOUSERSITE=1
export PYTORCH_ALLOC_CONF="${PYTORCH_ALLOC_CONF:-expandable_segments:True}"
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export NCCL_P2P_DISABLE="${NCCL_P2P_DISABLE:-1}"
export HF_HOME="$CACHE_ROOT/huggingface"
export HUGGINGFACE_HUB_CACHE="$CACHE_ROOT/huggingface/hub"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export TMPDIR="$CACHE_ROOT/tmp"

emit_event extracting_frames 0 "Preparing contiguous WorldMirror chunks"
PYTHONPATH="$WORLDMIRROR_REPO${PYTHONPATH:+:$PYTHONPATH}" \
    "$WORLDMIRROR_PYTHON" "$SCRIPT_DIR/prepare_worldmirror_chunks.py" \
    --input "$MODEL_INPUT" \
    --output-root "$WORLDMIRROR_INPUT_DIR" \
    --manifest "$WORLDMIRROR_MANIFEST" \
    --target-size "$TARGET_SIZE" \
    --sample-fps "$WORLDMIRROR_SAMPLE_FPS" \
    --chunk-frames "$WORLDMIRROR_CHUNK_FRAMES" \
    --overlap-frames "$WORLDMIRROR_OVERLAP_FRAMES" \
    2>&1 | tee "$LOG_DIR/01_worldmirror_frames.log"

emit_event extracting_frames 45 "Decoding full-resolution COLMAP frames at 8 FPS"
ffmpeg -hide_banner -y -i "$MODEL_INPUT" -map 0:v:0 -an \
    -vf "fps=$FPS" -start_number 0 "$COLMAP_DATASET/input/%06d.png" \
    2>&1 | tee "$LOG_DIR/02_colmap_frames.log"
FRAME_COUNT="$(find "$COLMAP_DATASET/input" -maxdepth 1 -type f -name '*.png' | wc -l)"
if [ "$FRAME_COUNT" -lt 20 ]; then
    echo "Scene reconstruction requires at least 20 decoded frames; got: $FRAME_COUNT" >&2
    exit 4
fi
emit_event extracting_frames 100 "Keyframes and ${FRAME_COUNT} full-resolution real frames are ready"

emit_event extracting_frames 100 "Selecting 300-400 main-map keyframes by motion and sharpness"
"$WORLDMIRROR_PYTHON" -u "$SCRIPT_DIR/select_sfm_keyframes.py" \
    --input-dir "$COLMAP_DATASET/input" \
    --output-dir "$SFM_KEYFRAME_DIR" \
    --manifest "$SFM_KEYFRAME_MANIFEST" \
    --metrics-csv "$SFM_KEYFRAME_METRICS" \
    --analysis-fps "$FPS" \
    --min-output-fps 4 \
    --target-motion-ratio 0.012 \
    --min-track-ratio 0.35 \
    --min-inliers 40 \
    --min-frames 300 \
    --max-frames 400 \
    2>&1 | tee "$LOG_DIR/02_sfm_keyframes.log"

"$COLMAP42_PYTHON" -u "$SCRIPT_DIR/prepare_worldmirror_fallback_chunks.py" \
    --primary-manifest "$WORLDMIRROR_MANIFEST" \
    --all-windows \
    --output-root "$WORLDMIRROR_FALLBACK_INPUT_DIR" \
    --manifest "$WORLDMIRROR_FALLBACK_ALL_MANIFEST" \
    --chunk-frames 8 \
    --overlap-frames 4 \
    2>&1 | tee "$LOG_DIR/02_worldmirror_fallback_candidates.log"

# The single queue worker serializes product jobs.  The file lock additionally
# prevents manual or stale scene launches from oversubscribing the configured GPUs.
exec 9>"$SCENE_GPU_LOCK_FILE"
if ! flock -n 9; then
    emit_event worldmirror 0 "The scene GPU pool is busy. Waiting for the active job to finish."
    flock 9
fi
printf '%s\n' "$$" >&9

run_worldmirror_precompute() {
    "$WORLDMIRROR_PYTHON" -u "$SCRIPT_DIR/run_worldmirror_chunks.py" \
        --manifest "$WORLDMIRROR_MANIFEST" \
        --output-root "$WORLDMIRROR_DIR" \
        --hyworld-repo "$WORLDMIRROR_REPO" \
        --python "$WORLDMIRROR_PYTHON" \
        --model-root "$WORLDMIRROR_MODEL_ROOT" \
        --gpus "$WORLDMIRROR_GPUS" \
        2>&1 | tee "$LOG_DIR/03_worldmirror_primary.log"
    "$WORLDMIRROR_PYTHON" -u "$SCRIPT_DIR/run_worldmirror_chunks.py" \
        --manifest "$WORLDMIRROR_FALLBACK_ALL_MANIFEST" \
        --output-root "$WORLDMIRROR_FALLBACK_DIR" \
        --hyworld-repo "$WORLDMIRROR_REPO" \
        --python "$WORLDMIRROR_PYTHON" \
        --model-root "$WORLDMIRROR_MODEL_ROOT" \
        --gpus "$WORLDMIRROR_GPUS" \
        2>&1 | tee "$LOG_DIR/03_worldmirror_fallback_candidates.log"
}

run_two_level_sfm() {
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="$SFM_GPUS"
    export OMP_NUM_THREADS="$SFM_LOOP_DETECTION_NUM_THREADS"
    export OPENBLAS_NUM_THREADS=1
    export MKL_NUM_THREADS=1
    export LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/run_colmap42_two_level.py" \
        --source-path "$COLMAP_DATASET" \
        --keyframe-manifest "$SFM_KEYFRAME_MANIFEST" \
        --colmap "$COLMAP42_BIN" \
        --camera OPENCV \
        --gpu-index "$LOCAL_SFM_GPU_INDICES" \
        --ba-gpu-index "$SFM_BA_GPU_INDEX" \
        --vocab-tree-path "$SFM_VOCAB_TREE_PATH" \
        --sequential-overlap 30 \
        --loop-detection-period 10 \
        --loop-detection-num-images 50 \
        --loop-detection-min-index-distance 30 \
        --loop-detection-num-threads "$SFM_LOOP_DETECTION_NUM_THREADS" \
        --recovery-min-registration-ratio 0.5 \
        --recovery-max-images 400 \
        2>&1 | tee "$LOG_DIR/04_colmap42_two_level.log"
}

emit_event worldmirror 0 "Running WorldMirror primary and recovery chunks alongside two-level SfM in separate GPU pools"
run_worldmirror_precompute &
WORLDMIRROR_PID=$!
run_two_level_sfm &
SFM_PID=$!
set +e
wait "$WORLDMIRROR_PID"
WORLDMIRROR_STATUS=$?
wait "$SFM_PID"
SFM_STATUS=$?
set -e
if [ "$WORLDMIRROR_STATUS" -ne 0 ] || [ "$SFM_STATUS" -ne 0 ]; then
    echo "Parallel reconstruction failed: WorldMirror=$WORLDMIRROR_STATUS SfM=$SFM_STATUS" >&2
    exit 4
fi
if grep -qE 'Falling back to CPU-based (dense|sparse) solvers' \
    "$LOG_DIR/04_colmap42_two_level.log"; then
    echo "Verified GPU BA unexpectedly fell back to a CPU Ceres solver" >&2
    exit 4
fi
if [ ! -s "$WORLDMIRROR_DIR/worldmirror_chunks.json" ] || \
   [ ! -s "$WORLDMIRROR_FALLBACK_DIR/worldmirror_chunks.json" ]; then
    echo "WorldMirror primary or fallback candidate output is incomplete" >&2
    exit 4
fi
emit_event worldmirror 100 "All WorldMirror candidates and two-level SfM are complete"
for required in cameras.bin images.bin points3D.bin; do
    if [ ! -s "$COLMAP_DATASET/sparse/0/$required" ]; then
        echo "COLMAP dataset is incomplete: $COLMAP_DATASET/sparse/0/$required" >&2
        exit 4
    fi
done
emit_event colmap 100 "COLMAP 4.2 camera trajectory is ready"

mkdir -p "$DATASET_DIR"
ln -s "$COLMAP_DATASET/images" "$DATASET_DIR/images"
ln -s "$COLMAP_DATASET/sparse" "$DATASET_DIR/sparse"
emit_event aligning 0 "Validating and aligning WorldMirror chunks"
LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/align_worldmirror_chunks.py" \
    --manifest "$WORLDMIRROR_MANIFEST" \
    --worldmirror-root "$WORLDMIRROR_DIR" \
    --target-sparse "$COLMAP_DATASET/sparse/0" \
    --output-root "$ALIGNED_DIR" \
    --target-fps "$FPS" \
    --workers 4 \
    --skip-failed \
    --allow-empty \
    2>&1 | tee "$LOG_DIR/05_alignment.log"

"$COLMAP42_PYTHON" -u "$SCRIPT_DIR/select_worldmirror_fallback_candidates.py" \
        --primary-manifest "$WORLDMIRROR_MANIFEST" \
        --alignment-summary "$ALIGNMENT_REPORT" \
        --candidate-manifest "$WORLDMIRROR_FALLBACK_ALL_MANIFEST" \
        --output-manifest "$WORLDMIRROR_FALLBACK_MANIFEST" \
        2>&1 | tee "$LOG_DIR/05_fallback_selection.log"
FALLBACK_CHUNKS="$(
    "$COLMAP42_PYTHON" - "$WORLDMIRROR_FALLBACK_MANIFEST" <<'PY'
import json
import sys
from pathlib import Path

print(len(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["chunks"]))
PY
)"
if [ "$FALLBACK_CHUNKS" -gt 0 ]; then
    emit_event aligning 70 "Validating the precomputed recovery windows"
    LD_LIBRARY_PATH="$COLMAP42_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
        "$COLMAP42_PYTHON" -u "$SCRIPT_DIR/align_worldmirror_chunks.py" \
        --manifest "$WORLDMIRROR_FALLBACK_MANIFEST" \
        --worldmirror-root "$WORLDMIRROR_FALLBACK_DIR" \
        --target-sparse "$COLMAP_DATASET/sparse/0" \
        --output-root "$ALIGNED_FALLBACK_DIR" \
        --target-fps "$FPS" \
        --workers 4 \
        --skip-failed \
        --allow-empty \
        2>&1 | tee "$LOG_DIR/05_fallback_alignment.log"
fi

mapfile -t ALIGNED_GAUSSIANS < <(
    "$COLMAP42_PYTHON" - \
        "$ALIGNMENT_REPORT" "$ALIGNED_DIR" \
        "$FALLBACK_ALIGNMENT_REPORT" "$ALIGNED_FALLBACK_DIR" <<'PY'
import json
import sys
from pathlib import Path

for report_name, root_name in zip(sys.argv[1::2], sys.argv[2::2], strict=True):
    report_path = Path(report_name)
    if not report_path.is_file():
        continue
    report = json.loads(report_path.read_text(encoding="utf-8"))
    root = Path(root_name)
    for chunk in report["chunks"]:
        if chunk["status"] == "aligned":
            print(root / f"chunk_{int(chunk['chunk_index']):03d}.ply")
PY
)
if [ "$FORCE_SFM_INITIALIZATION" = "1" ]; then
    # Controlled ablation: WorldMirror may still be precomputed in parallel,
    # but none of its Gaussians can enter initialization or optimization.
    ALIGNED_GAUSSIANS=()
fi
TRAINING_INIT_TYPE="ffgs"
TRAINER_ENTRYPOINT="simple_trainer_worldmirror.py"
if [ "${#ALIGNED_GAUSSIANS[@]}" -eq 0 ]; then
    # A feed-forward trajectory is not guaranteed to be related to the real
    # SfM trajectory by one global Sim(3).  Never weaken the geometric gate or
    # inject a misaligned prior.  The COLMAP model is already a complete gsplat
    # input, so keep the same optimizer budget and initialize from its verified
    # sparse points instead of failing the whole job at the alignment boundary.
    TRAINING_INIT_TYPE="sfm"
    # The WorldMirror entrypoint deliberately stops densification at step 1000
    # because its normal input already contains millions of Gaussians.  Sparse
    # COLMAP points need gsplat's standard 3DGS densification schedule instead.
    TRAINER_ENTRYPOINT="simple_trainer.py"
    if [ "$FORCE_SFM_INITIALIZATION" = "1" ]; then
        MERGE_SKIP_REASON="forced_sfm_initialization_for_ablation"
    else
        MERGE_SKIP_REASON="no_worldmirror_chunk_passed_geometric_alignment"
    fi
    "$COLMAP42_PYTHON" - "$MERGE_REPORT" "$MERGE_SKIP_REASON" <<'PY'
import json
import sys
from pathlib import Path

Path(sys.argv[1]).write_text(
    json.dumps(
        {
            "schema_version": 1,
            "status": "skipped",
            "reason": sys.argv[2],
            "initialization": "colmap_sparse_points",
            "inputs": [],
        },
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    + "\n",
    encoding="utf-8",
)
PY
    if [ "$FORCE_SFM_INITIALIZATION" = "1" ]; then
        emit_event aligning 100 "SfM-only comparison excludes the WorldMirror prior and reconstructs from real image geometry"
    else
        emit_event aligning 100 "The generated prior failed geometric consistency checks. Continuing with verified real image geometry."
    fi
else
    "$REFINE_PYTHON" "$SCRIPT_DIR/merge_gaussian_chunks.py" \
        --inputs "${ALIGNED_GAUSSIANS[@]}" \
        --output "$DATASET_DIR/gaussians.ply" \
        --report "$MERGE_REPORT" \
        --max-gaussians "$WORLDMIRROR_MAX_GAUSSIANS" \
        2>&1 | tee "$LOG_DIR/05_gaussian_merge.log"
    emit_event aligning 100 "Aligned and merged reliable chunks, skipping invalid transitions"
fi
printf 'training_init_type=%q\n' "$TRAINING_INIT_TYPE" >> "$PROJECT_DIR/run.env"
printf 'trainer_entrypoint=%q\n' "$TRAINER_ENTRYPOINT" >> "$PROJECT_DIR/run.env"

TRAINER_ROOT="$REFINE_REPO/submodules/gsplat/examples"
emit_event training 0 "Starting 10,000-step gsplat DefaultStrategy SH3 optimization on ${GPU_COUNT} GPUs (batch ${GSPLAT_BATCH_SIZE} per GPU)"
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
    # This PCIe-only A100 host deadlocks in NCCL 2.27's P2P/cuMem path at the
    # first collective. Force the stable shared-memory transport for gsplat.
    export PYTHONUNBUFFERED=1
    export NCCL_CUMEM_ENABLE=0
    export NCCL_P2P_DISABLE=1
    export NCCL_IB_DISABLE=1
    export TORCH_NCCL_ASYNC_ERROR_HANDLING=1
    /usr/bin/time -v -o "$LOG_DIR/06_train.time" \
        "$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default \
        --data-dir "$DATASET_DIR" \
        --data-factor 1 \
        --batch-size "$GSPLAT_BATCH_SIZE" \
        --result-dir "$REFINE_DIR" \
        --test-every 8 \
        --max-steps "$ITERATIONS" \
        --eval-steps "$ITERATIONS" \
        --save-steps "$ITERATIONS" \
        --ply-steps "$ITERATIONS" \
        --init-type "$TRAINING_INIT_TYPE" \
        --sh-degree "$SH_DEGREE" \
        --sh-degree-interval "$SH_DEGREE_INTERVAL" \
        --strategy.prune-opa "$GSPLAT_PRUNE_OPA" \
        --packed --disable-viewer --disable-video --no-save-ply
) 2>&1 | tee "$LOG_DIR/06_train.log"

CHECKPOINTS=()
for ((rank = 0; rank < GPU_COUNT; rank++)); do
    checkpoint="$REFINE_DIR/ckpts/ckpt_${FINAL_STEP}_rank${rank}.pt"
    if [ ! -s "$checkpoint" ]; then
        echo "Missing distributed checkpoint shard: $checkpoint" >&2
        exit 5
    fi
    CHECKPOINTS+=("$checkpoint")
done

emit_event training 92 "Merging Gaussian shards from ${GPU_COUNT} GPUs"
"$REFINE_PYTHON" "$SCRIPT_DIR/merge_distributed_gsplat.py" \
    --checkpoint-dir "$REFINE_DIR/ckpts" \
    --step "$FINAL_STEP" \
    --output-checkpoint "$RESULT_DIR/checkpoint.pt" \
    --output-ply "$RESULT_DIR/model.ply" \
    2>&1 | tee "$LOG_DIR/07_merge.log"

emit_event training 96 "Evaluating the full model on held-out real views"
(
    cd "$TRAINER_ROOT"
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="${GPU_IDS[0]}"
    export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
    export PATH="$CUDA_HOME/bin:$PATH"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
    export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
    "$REFINE_PYTHON" -u "$TRAINER_ENTRYPOINT" default \
        --data-dir "$DATASET_DIR" \
        --data-factor 1 \
        --result-dir "$FULL_EVAL_DIR" \
        --test-every 8 \
        --ckpt "${CHECKPOINTS[@]}" \
        --init-type "$TRAINING_INIT_TYPE" \
        --sh-degree "$SH_DEGREE" \
        --packed --disable-viewer --disable-video
) 2>&1 | tee "$LOG_DIR/08_full_eval.log"

emit_event training 98 "Rendering the preview along the real camera trajectory"
RENDER_COMMAND=(
    "$REFINE_PYTHON" "$SCRIPT_DIR/render_distributed_gsplat_video.py"
    --data-dir "$DATASET_DIR"
    --output "$RESULT_DIR/trajectory_color.mp4"
    --fps "$FPS"
)
# The official sparse-SfM trainer normalizes the COLMAP world, while the
# WorldMirror trainer deliberately keeps its already aligned world unchanged.
# Render with the exact same convention used by the selected trainer.
if [ "$TRAINING_INIT_TYPE" = "sfm" ]; then
    RENDER_COMMAND+=(--normalize-world-space)
fi
for checkpoint in "${CHECKPOINTS[@]}"; do
    RENDER_COMMAND+=(--checkpoint "$checkpoint")
done
(
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="${GPU_IDS[0]}"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    "${RENDER_COMMAND[@]}"
) 2>&1 | tee "$LOG_DIR/09_preview.log"
emit_event training 100 "High-quality scene optimization, evaluation, and preview are complete"

VALIDATION_STATS="$FULL_EVAL_DIR/stats/val_step${FINAL_STEP}.json"
for required in "$RESULT_DIR/model.ply" "$RESULT_DIR/checkpoint.pt" \
    "$RESULT_DIR/trajectory_color.mp4" "$VALIDATION_STATS"; do
    if [ ! -s "$required" ]; then
        echo "Scene pipeline did not publish required output: $required" >&2
        exit 5
    fi
done

emit_event exporting 20 "Collecting the high-quality scene reconstruction results"
"$REFINE_PYTHON" "$SCRIPT_DIR/summarize_scene_accuracy.py" \
    --project-dir "$PROJECT_DIR" \
    --worldmirror-manifest "$WORLDMIRROR_MANIFEST" \
    --colmap-manifest "$COLMAP_DATASET/colmap42_two_level_manifest.json" \
    --alignment "$ALIGNMENT_REPORT" \
    --fallback-alignment "$FALLBACK_ALIGNMENT_REPORT" \
    --merge-report "$MERGE_REPORT" \
    --initialization "$TRAINING_INIT_TYPE" \
    --validation-stats "$VALIDATION_STATS" \
    --model "$RESULT_DIR/model.ply" \
    --checkpoint "$RESULT_DIR/checkpoint.pt" \
    --preview "$RESULT_DIR/trajectory_color.mp4" \
    --gpus "$GPUS" \
    --batch-size "$GSPLAT_BATCH_SIZE" \
    --training-steps "$ITERATIONS" \
    --sh-degree "$SH_DEGREE" \
    --started-at "$START_EPOCH" \
    2>&1 | tee "$LOG_DIR/10_summary.log"

END_EPOCH="$(date +%s)"
{
    printf 'end_epoch=%q\n' "$END_EPOCH"
    printf 'wall_seconds=%q\n' "$((END_EPOCH - START_EPOCH))"
} >> "$PROJECT_DIR/run.env"
emit_event exporting 25 "PLY, checkpoint, and preview are ready. Waiting for mobile model compression."

printf '\nCompleted.\nModel: %s\nCheckpoint: %s\nPreview: %s\nSummary: %s\n' \
    "$RESULT_DIR/model.ply" "$RESULT_DIR/checkpoint.pt" \
    "$RESULT_DIR/trajectory_color.mp4" "$PROJECT_DIR/summary.json"
