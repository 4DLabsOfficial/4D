#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [ "$#" -ne 3 ]; then
    echo "Usage: GPU=6 PORT=8899 $0 COLMAP_DATASET CHECKPOINT OUTPUT_DIR" >&2
    exit 1
fi

DATASET_DIR="$(realpath -- "$1")"
CHECKPOINT="$(realpath -- "$2")"
OUTPUT_DIR="$(realpath -m -- "$3")"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
ENV_DIR="${ENV_DIR:-$DATA_ROOT/conda_envs/gsplat-ppisp}"
GSPLAT_ROOT="${GSPLAT_ROOT:-$DATA_ROOT/projects/3dgs-deps/gsplat}"
CACHE_ROOT="${CACHE_ROOT:-$DATA_ROOT/.cache/gsplat-ppisp}"
CONDA_ROOT="${CONDA_ROOT:-/home/developer/miniconda3}"
GPU="${GPU:-6}"
PORT="${PORT:-8899}"
TEST_EVERY="${TEST_EVERY:-8}"
ITERATIONS="${ITERATIONS:-10000}"
PPISP_ACTIVATION_STEP="${PPISP_ACTIVATION_STEP:-$((ITERATIONS * 4 / 5))}"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"

case "$OUTPUT_DIR" in
    /data/*) ;;
    *)
        echo "OUTPUT_DIR must be located below /data: $OUTPUT_DIR" >&2
        exit 2
        ;;
esac

if [ ! -d "$DATASET_DIR/images" ] || [ ! -d "$DATASET_DIR/sparse/0" ]; then
    echo "COLMAP dataset must contain images/ and sparse/0/: $DATASET_DIR" >&2
    exit 2
fi
if [ ! -f "$CHECKPOINT" ]; then
    echo "Checkpoint not found: $CHECKPOINT" >&2
    exit 2
fi

mkdir -p "$OUTPUT_DIR" "$CACHE_ROOT/tmp" "$CACHE_ROOT/torch_extensions" "$CACHE_ROOT/cuda"

set +u
source "$CONDA_ROOT/etc/profile.d/conda.sh"
conda activate "$ENV_DIR"
set -u

export CUDA_DEVICE_ORDER=PCI_BUS_ID
export CUDA_VISIBLE_DEVICES="$GPU"
export CUDA_HOME="$ENV_DIR"
export PATH="$CUDA_HOME/bin:$PATH"
export PYTHONNOUSERSITE=1
export TMPDIR="$CACHE_ROOT/tmp"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
export NUM_CHANNELS="3,4"
export GSPLAT_EXAMPLES="$GSPLAT_ROOT/examples"
export PPISP_VIEWER_CAMERA_INDEX="${PPISP_VIEWER_CAMERA_INDEX:-0}"

exec "$ENV_DIR/bin/python" "$SCRIPT_DIR/run_gsplat_ppisp_viewer.py" default \
    --data-dir "$DATASET_DIR" \
    --data-factor 1 \
    --result-dir "$OUTPUT_DIR" \
    --test-every "$TEST_EVERY" \
    --max-steps "$ITERATIONS" \
    --packed \
    --no-load-exposure \
    --post-processing ppisp \
    --ppisp-controller-activation-num-steps "$PPISP_ACTIVATION_STEP" \
    --ckpt "$CHECKPOINT" \
    --port "$PORT" \
    --disable-video
