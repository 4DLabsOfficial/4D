#!/usr/bin/env bash
set -Eeuo pipefail

# Accuracy-first experimental refinement:
#   1. retain WorldMirror's dense Gaussian output as the initial 3D prior;
#   2. use an independently optimized COLMAP model for every camera pose;
#   3. align the Gaussian prior into COLMAP space with robust Sim(3);
#   4. train high-order SH on multiple GPUs for the full requested step count.
#
# Unlike the earlier hybrid experiment, TRAINING_STEPS is never divided by the
# GPU count. Each rank consumes a different real view at every global step.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

if [ "$#" -ne 3 ]; then
    echo "Usage: GPUS=0,1,2,6 $0 WORLDMIRROR_PROJECT COLMAP_DATASET PROJECT_DIR" >&2
    exit 1
fi

WORLDMIRROR_PROJECT="$(realpath -- "$1")"
COLMAP_DATASET="$(realpath -- "$2")"
PROJECT_DIR="$(realpath -m -- "$3")"
DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
GPUS="${GPUS:-0,1,2,6}"
TARGET_FPS="${TARGET_FPS:-8}"
TRAINING_STEPS="${TRAINING_STEPS:-10000}"
SH_DEGREE="${SH_DEGREE:-3}"
SH_DEGREE_INTERVAL="${SH_DEGREE_INTERVAL:-1000}"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"

COLMAP42_PYTHON="${COLMAP42_PYTHON:-$DATA_ROOT/venvs/pycolmap-cuda12-4.2/bin/python}"
REFINE_PYTHON="${WORLDMIRROR_REFINE_PYTHON:-$DATA_ROOT/venvs/worldmirror-refine/bin/python}"
REFINE_REPO="${WORLDMIRROR_REFINE_REPO:-$DATA_ROOT/projects/3dgs-deps/HunyuanWorld-Mirror}"
PYCOLMAP2_ROOT="${WORLDMIRROR_PYCOLMAP_ROOT:-$DATA_ROOT/projects/3dgs-deps/pycolmap2-rmbrualla}"
CACHE_ROOT="${SCENE_ACCURACY_CACHE_ROOT:-$DATA_ROOT/.cache/scene-accuracy}"

WORLDMIRROR_SPARSE="$WORLDMIRROR_PROJECT/worldmirror/sparse/0"
WORLDMIRROR_GAUSSIANS="$WORLDMIRROR_PROJECT/worldmirror/gaussians.ply"
WORLDMIRROR_MANIFEST="$WORLDMIRROR_PROJECT/frames/manifest.json"
TARGET_SPARSE="$COLMAP_DATASET/sparse/0"
TARGET_IMAGES="$COLMAP_DATASET/images"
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
    echo "TRAINING_STEPS must be a positive integer: $TRAINING_STEPS" >&2
    exit 2
fi
if ! [[ "$SH_DEGREE" =~ ^[0-3]$ ]]; then
    echo "SH_DEGREE must be between 0 and 3: $SH_DEGREE" >&2
    exit 2
fi

for required in \
    "$WORLDMIRROR_SPARSE/cameras.bin" \
    "$WORLDMIRROR_SPARSE/images.bin" \
    "$WORLDMIRROR_GAUSSIANS" \
    "$WORLDMIRROR_MANIFEST" \
    "$TARGET_SPARSE/cameras.bin" \
    "$TARGET_SPARSE/images.bin" \
    "$TARGET_SPARSE/points3D.bin" \
    "$TARGET_IMAGES" \
    "$REFINE_REPO/submodules/gsplat/examples/simple_trainer_worldmirror.py"; do
    if [ ! -e "$required" ]; then
        echo "Required input or dependency is unavailable: $required" >&2
        exit 2
    fi
done
for executable in "$COLMAP42_PYTHON" "$REFINE_PYTHON"; do
    if [ ! -x "$executable" ]; then
        echo "Required Python environment is unavailable: $executable" >&2
        exit 2
    fi
done

IFS=',' read -r -a GPU_IDS <<< "$GPUS"
GPU_COUNT="${#GPU_IDS[@]}"
if [ "$GPU_COUNT" -lt 2 ]; then
    echo "At least two GPUs are required; got: $GPUS" >&2
    exit 2
fi
declare -A SEEN_GPUS=()
for gpu_id in "${GPU_IDS[@]}"; do
    if ! [[ "$gpu_id" =~ ^[0-7]$ ]] || [ -n "${SEEN_GPUS[$gpu_id]:-}" ]; then
        echo "GPU IDs must be unique integers from 0 through 7: $GPUS" >&2
        exit 2
    fi
    SEEN_GPUS[$gpu_id]=1
    if [[ "$gpu_id" =~ ^(3|4|5)$ ]] && [ "${ALLOW_PRODUCTION_GPUS:-0}" != "1" ]; then
        echo "GPU $gpu_id belongs to an online worker; drain it and set ALLOW_PRODUCTION_GPUS=1" >&2
        exit 2
    fi
done

FINAL_STEP=$((TRAINING_STEPS - 1))
START_EPOCH="$(date +%s)"
mkdir -p \
    "$DATASET_DIR" "$REFINE_DIR" "$FULL_EVAL_DIR" "$RESULT_DIR" "$LOG_DIR" \
    "$CACHE_ROOT/torch_extensions" "$CACHE_ROOT/cuda" "$CACHE_ROOT/tmp"
ln -s "$TARGET_IMAGES" "$DATASET_DIR/images"
ln -s "$(dirname -- "$TARGET_SPARSE")" "$DATASET_DIR/sparse"

{
    printf 'algorithm=%q\n' "worldmirror-sim3-colmap-multigpu-sh${SH_DEGREE}"
    printf 'worldmirror_project=%q\n' "$WORLDMIRROR_PROJECT"
    printf 'colmap_dataset=%q\n' "$COLMAP_DATASET"
    printf 'project_dir=%q\n' "$PROJECT_DIR"
    printf 'gpus=%q\n' "$GPUS"
    printf 'gpu_count=%q\n' "$GPU_COUNT"
    printf 'target_fps=%q\n' "$TARGET_FPS"
    printf 'training_steps=%q\n' "$TRAINING_STEPS"
    printf 'global_batch_size=%q\n' "$GPU_COUNT"
    printf 'real_view_observations=%q\n' "$((TRAINING_STEPS * GPU_COUNT))"
    printf 'sh_degree=%q\n' "$SH_DEGREE"
    printf 'sh_degree_interval=%q\n' "$SH_DEGREE_INTERVAL"
    printf 'start_epoch=%q\n' "$START_EPOCH"
    printf 'git_revision=%q\n' "$(git -C "$REPO_ROOT" rev-parse HEAD)"
} > "$PROJECT_DIR/run.env"

export PYTHONNOUSERSITE=1
export PYTORCH_ALLOC_CONF="${PYTORCH_ALLOC_CONF:-expandable_segments:True}"
export NCCL_P2P_DISABLE="${NCCL_P2P_DISABLE:-1}"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export TMPDIR="$CACHE_ROOT/tmp"

"$COLMAP42_PYTHON" -u "$SCRIPT_DIR/align_worldmirror_gaussians.py" \
    --worldmirror-sparse "$WORLDMIRROR_SPARSE" \
    --worldmirror-manifest "$WORLDMIRROR_MANIFEST" \
    --worldmirror-gaussians "$WORLDMIRROR_GAUSSIANS" \
    --target-sparse "$TARGET_SPARSE" \
    --output-gaussians "$DATASET_DIR/gaussians.ply" \
    --report "$PROJECT_DIR/alignment.json" \
    --target-fps "$TARGET_FPS" \
    2>&1 | tee "$LOG_DIR/01_alignment.log"

TRAINER_ROOT="$REFINE_REPO/submodules/gsplat/examples"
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
    /usr/bin/time -v -o "$LOG_DIR/02_train.time" \
        "$REFINE_PYTHON" -u simple_trainer_worldmirror.py default \
        --data-dir "$DATASET_DIR" \
        --data-factor 1 \
        --result-dir "$REFINE_DIR" \
        --test-every 8 \
        --max-steps "$TRAINING_STEPS" \
        --eval-steps "$TRAINING_STEPS" \
        --save-steps "$TRAINING_STEPS" \
        --ply-steps "$TRAINING_STEPS" \
        --init-type ffgs \
        --sh-degree "$SH_DEGREE" \
        --sh-degree-interval "$SH_DEGREE_INTERVAL" \
        --packed \
        --disable-viewer \
        --disable-video \
        --no-save-ply
) 2>&1 | tee "$LOG_DIR/02_train.log"

"$REFINE_PYTHON" "$SCRIPT_DIR/merge_distributed_gsplat.py" \
    --checkpoint-dir "$REFINE_DIR/ckpts" \
    --step "$FINAL_STEP" \
    --output-checkpoint "$RESULT_DIR/checkpoint.pt" \
    --output-ply "$RESULT_DIR/model.ply" \
    2>&1 | tee "$LOG_DIR/03_merge.log"

CHECKPOINTS=()
for ((rank = 0; rank < GPU_COUNT; rank++)); do
    checkpoint="$REFINE_DIR/ckpts/ckpt_${FINAL_STEP}_rank${rank}.pt"
    if [ ! -f "$checkpoint" ]; then
        echo "Missing distributed checkpoint shard: $checkpoint" >&2
        exit 5
    fi
    CHECKPOINTS+=("$checkpoint")
done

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
        --packed \
        --disable-viewer \
        --disable-video
) 2>&1 | tee "$LOG_DIR/04_full_eval.log"

END_EPOCH="$(date +%s)"
{
    printf 'end_epoch=%q\n' "$END_EPOCH"
    printf 'wall_seconds=%q\n' "$((END_EPOCH - START_EPOCH))"
} >> "$PROJECT_DIR/run.env"

printf '\nCompleted.\nModel: %s\nMetrics: %s\n' \
    "$RESULT_DIR/model.ply" "$FULL_EVAL_DIR/stats/val_step${FINAL_STEP}.json"
