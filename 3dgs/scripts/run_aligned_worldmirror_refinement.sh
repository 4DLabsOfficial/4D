#!/usr/bin/env bash
set -Eeuo pipefail

# Refine an already aligned WorldMirror Gaussian prior against one verified
# COLMAP component.  This wrapper does not change the upstream gsplat trainer;
# it only prepares its Graphdeco-style dataset and collects complete artifacts.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

if [ "$#" -ne 3 ]; then
    echo "Usage: GPUS=0,2,6 $0 COLMAP_DATASET ALIGNED_GAUSSIANS PROJECT_DIR" >&2
    exit 1
fi

COLMAP_DATASET="$(realpath -- "$1")"
ALIGNED_GAUSSIANS="$(realpath -- "$2")"
PROJECT_DIR="$(realpath -m -- "$3")"
DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
GPUS="${GPUS:-0,2,6}"
GSPLAT_BATCH_SIZE="${GSPLAT_BATCH_SIZE:-1}"
TRAINING_STEPS="${TRAINING_STEPS:-10000}"
SH_DEGREE="${SH_DEGREE:-3}"
SH_DEGREE_INTERVAL="${SH_DEGREE_INTERVAL:-1000}"
GSPLAT_PRUNE_OPA="${GSPLAT_PRUNE_OPA:-0.005}"
PREVIEW_FPS="${PREVIEW_FPS:-8}"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"

REFINE_PYTHON="${WORLDMIRROR_REFINE_PYTHON:-$DATA_ROOT/venvs/worldmirror-refine/bin/python}"
REFINE_REPO="${WORLDMIRROR_REFINE_REPO:-$DATA_ROOT/projects/3dgs-deps/HunyuanWorld-Mirror}"
PYCOLMAP2_ROOT="${WORLDMIRROR_PYCOLMAP_ROOT:-$DATA_ROOT/projects/3dgs-deps/pycolmap2-rmbrualla}"
CACHE_ROOT="${SCENE_ACCURACY_CACHE_ROOT:-$DATA_ROOT/.cache/scene-accuracy}"
TRAINER_ROOT="$REFINE_REPO/submodules/gsplat/examples"

DATASET_DIR="$PROJECT_DIR/dataset"
REFINE_DIR="$PROJECT_DIR/refined"
FULL_EVAL_DIR="$PROJECT_DIR/full-eval"
RESULT_DIR="$PROJECT_DIR/results"
LOG_DIR="$PROJECT_DIR/logs"

case "$PROJECT_DIR" in
    /data/*) ;;
    *)
        echo "PROJECT_DIR must be below /data: $PROJECT_DIR" >&2
        exit 2
        ;;
esac
if [ -e "$PROJECT_DIR" ]; then
    echo "Refusing to overwrite an existing experiment: $PROJECT_DIR" >&2
    exit 3
fi
if ! [[ "$TRAINING_STEPS" =~ ^[1-9][0-9]*$ ]]; then
    echo "TRAINING_STEPS must be positive: $TRAINING_STEPS" >&2
    exit 2
fi
if ! [[ "$GSPLAT_BATCH_SIZE" =~ ^[1-9][0-9]*$ ]]; then
    echo "GSPLAT_BATCH_SIZE must be a positive integer: $GSPLAT_BATCH_SIZE" >&2
    exit 2
fi
if ! [[ "$SH_DEGREE" =~ ^[0-3]$ ]]; then
    echo "SH_DEGREE must be between 0 and 3: $SH_DEGREE" >&2
    exit 2
fi

for required in \
    "$COLMAP_DATASET/images" \
    "$COLMAP_DATASET/sparse/0/cameras.bin" \
    "$COLMAP_DATASET/sparse/0/images.bin" \
    "$COLMAP_DATASET/sparse/0/points3D.bin" \
    "$ALIGNED_GAUSSIANS" \
    "$TRAINER_ROOT/simple_trainer_worldmirror.py" \
    "$REFINE_PYTHON"; do
    if [ ! -e "$required" ]; then
        echo "Required input or dependency is unavailable: $required" >&2
        exit 2
    fi
done

IFS=',' read -r -a GPU_IDS <<< "$GPUS"
GPU_COUNT="${#GPU_IDS[@]}"
if [ "$GPU_COUNT" -lt 2 ]; then
    echo "At least two GPUs are required: $GPUS" >&2
    exit 2
fi
GLOBAL_BATCH_SIZE=$((GPU_COUNT * GSPLAT_BATCH_SIZE))
declare -A SEEN_GPUS=()
for gpu_id in "${GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${SEEN_GPUS[$gpu_id]:-}" ]; then
        echo "GPU IDs must be unique integers from 0 through 7: $GPUS" >&2
        exit 2
    fi
    SEEN_GPUS[$gpu_id]=1
done

FINAL_STEP=$((TRAINING_STEPS - 1))
START_EPOCH="$(date +%s)"
mkdir -p \
    "$DATASET_DIR" "$REFINE_DIR" "$FULL_EVAL_DIR" "$RESULT_DIR" "$LOG_DIR" \
    "$CACHE_ROOT/torch_extensions" "$CACHE_ROOT/cuda" "$CACHE_ROOT/tmp"
ln -s "$COLMAP_DATASET/images" "$DATASET_DIR/images"
ln -s "$COLMAP_DATASET/sparse" "$DATASET_DIR/sparse"
if ! ln "$ALIGNED_GAUSSIANS" "$DATASET_DIR/gaussians.ply" 2>/dev/null; then
    cp --reflink=auto "$ALIGNED_GAUSSIANS" "$DATASET_DIR/gaussians.ply"
fi

{
    printf 'algorithm=%q\n' "aligned-worldmirror-colmap-gsplat-default-sh${SH_DEGREE}"
    printf 'git_revision=%q\n' "$(git -C "$REPO_ROOT" rev-parse HEAD)"
    printf 'colmap_dataset=%q\n' "$COLMAP_DATASET"
    printf 'aligned_gaussians=%q\n' "$ALIGNED_GAUSSIANS"
    printf 'project_dir=%q\n' "$PROJECT_DIR"
    printf 'gpus=%q\n' "$GPUS"
    printf 'gpu_count=%q\n' "$GPU_COUNT"
    printf 'batch_size_per_gpu=%q\n' "$GSPLAT_BATCH_SIZE"
    printf 'training_steps=%q\n' "$TRAINING_STEPS"
    printf 'global_batch_size=%q\n' "$GLOBAL_BATCH_SIZE"
    printf 'real_view_observations=%q\n' "$((TRAINING_STEPS * GLOBAL_BATCH_SIZE))"
    printf 'sh_degree=%q\n' "$SH_DEGREE"
    printf 'gsplat_prune_opa=%q\n' "$GSPLAT_PRUNE_OPA"
    printf 'start_epoch=%q\n' "$START_EPOCH"
} > "$PROJECT_DIR/run.env"

export PYTHONNOUSERSITE=1
export PYTORCH_ALLOC_CONF="${PYTORCH_ALLOC_CONF:-expandable_segments:True}"
export NCCL_CUMEM_ENABLE="${NCCL_CUMEM_ENABLE:-0}"
export NCCL_P2P_DISABLE="${NCCL_P2P_DISABLE:-1}"
export NCCL_IB_DISABLE="${NCCL_IB_DISABLE:-1}"
export TORCH_NCCL_ASYNC_ERROR_HANDLING="${TORCH_NCCL_ASYNC_ERROR_HANDLING:-1}"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export TMPDIR="$CACHE_ROOT/tmp"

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
    /usr/bin/time -v -o "$LOG_DIR/01_train.time" \
        "$REFINE_PYTHON" -u simple_trainer_worldmirror.py default \
        --data-dir "$DATASET_DIR" \
        --data-factor 1 \
        --batch-size "$GSPLAT_BATCH_SIZE" \
        --result-dir "$REFINE_DIR" \
        --test-every 8 \
        --max-steps "$TRAINING_STEPS" \
        --eval-steps "$TRAINING_STEPS" \
        --save-steps "$TRAINING_STEPS" \
        --ply-steps "$TRAINING_STEPS" \
        --init-type ffgs \
        --sh-degree "$SH_DEGREE" \
        --sh-degree-interval "$SH_DEGREE_INTERVAL" \
        --strategy.prune-opa "$GSPLAT_PRUNE_OPA" \
        --packed --disable-viewer --disable-video --no-save-ply
) 2>&1 | tee "$LOG_DIR/01_train.log"

CHECKPOINTS=()
for ((rank = 0; rank < GPU_COUNT; rank++)); do
    checkpoint="$REFINE_DIR/ckpts/ckpt_${FINAL_STEP}_rank${rank}.pt"
    if [ ! -s "$checkpoint" ]; then
        echo "Missing distributed checkpoint shard: $checkpoint" >&2
        exit 5
    fi
    CHECKPOINTS+=("$checkpoint")
done

"$REFINE_PYTHON" "$SCRIPT_DIR/merge_distributed_gsplat.py" \
    --checkpoint-dir "$REFINE_DIR/ckpts" \
    --step "$FINAL_STEP" \
    --output-checkpoint "$RESULT_DIR/checkpoint.pt" \
    --output-ply "$RESULT_DIR/model.ply" \
    2>&1 | tee "$LOG_DIR/02_merge.log"

(
    cd "$TRAINER_ROOT"
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="${GPU_IDS[0]}"
    export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
    export PATH="$CUDA_HOME/bin:$PATH"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
    export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
    "$REFINE_PYTHON" -u simple_trainer_worldmirror.py default \
        --data-dir "$DATASET_DIR" \
        --data-factor 1 \
        --result-dir "$FULL_EVAL_DIR" \
        --test-every 8 \
        --ckpt "${CHECKPOINTS[@]}" \
        --sh-degree "$SH_DEGREE" \
        --packed --disable-viewer --disable-video
) 2>&1 | tee "$LOG_DIR/03_full_eval.log"

RENDER_COMMAND=(
    "$REFINE_PYTHON" "$SCRIPT_DIR/render_distributed_gsplat_video.py"
    --data-dir "$DATASET_DIR"
    --output "$RESULT_DIR/trajectory_color.mp4"
    --fps "$PREVIEW_FPS"
)
for checkpoint in "${CHECKPOINTS[@]}"; do
    RENDER_COMMAND+=(--checkpoint "$checkpoint")
done
(
    export CUDA_DEVICE_ORDER=PCI_BUS_ID
    export CUDA_VISIBLE_DEVICES="${GPU_IDS[0]}"
    export PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT${PYTHONPATH:+:$PYTHONPATH}"
    "${RENDER_COMMAND[@]}"
) 2>&1 | tee "$LOG_DIR/04_preview.log"

END_EPOCH="$(date +%s)"
{
    printf 'end_epoch=%q\n' "$END_EPOCH"
    printf 'wall_seconds=%q\n' "$((END_EPOCH - START_EPOCH))"
} >> "$PROJECT_DIR/run.env"

printf '\nCompleted.\nModel: %s\nMetrics: %s\nPreview: %s\n' \
    "$RESULT_DIR/model.ply" \
    "$FULL_EVAL_DIR/stats/val_step${FINAL_STEP}.json" \
    "$RESULT_DIR/trajectory_color.mp4"
