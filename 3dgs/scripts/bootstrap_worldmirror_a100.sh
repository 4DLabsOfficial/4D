#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
CONDA_ROOT="${CONDA_ROOT:-/home/developer/miniconda3}"
DEPS_ROOT="${DEPS_ROOT:-$DATA_ROOT/projects/3dgs-deps}"
ENV_DIR="${WORLDMIRROR_ENV_DIR:-$DATA_ROOT/conda_envs/hyworld2}"
HY_WORLD_ROOT="${WORLDMIRROR_REPO:-$DEPS_ROOT/HY-World-2.0}"
MODEL_ROOT="${WORLDMIRROR_MODEL_ROOT:-$DATA_ROOT/models/HY-World-2.0}"
CACHE_ROOT="${WORLDMIRROR_CACHE_ROOT:-$DATA_ROOT/.cache/hyworld2}"

case "$DATA_ROOT:$ENV_DIR:$HY_WORLD_ROOT:$MODEL_ROOT:$CACHE_ROOT" in
    /data/*:/data/*:/data/*:/data/*:/data/*) ;;
    *)
        echo "WorldMirror environment, sources, models, and cache must be below /data" >&2
        exit 2
        ;;
esac

if [ ! -x "$CONDA_ROOT/bin/conda" ]; then
    echo "Conda not found: $CONDA_ROOT/bin/conda" >&2
    exit 2
fi

mkdir -p \
    "$DEPS_ROOT" \
    "$(dirname -- "$ENV_DIR")" \
    "$MODEL_ROOT" \
    "$CACHE_ROOT/conda_pkgs" \
    "$CACHE_ROOT/pip" \
    "$CACHE_ROOT/tmp" \
    "$CACHE_ROOT/torch_extensions" \
    "$CACHE_ROOT/huggingface"

export CONDA_PKGS_DIRS="$CACHE_ROOT/conda_pkgs"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export TMPDIR="$CACHE_ROOT/tmp"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export HF_HOME="$CACHE_ROOT/huggingface"
export HUGGINGFACE_HUB_CACHE="$CACHE_ROOT/huggingface/hub"
export PYTHONNOUSERSITE=1

echo "[1/7] Fetch pinned HY-World-2.0 source"
if [ ! -d "$HY_WORLD_ROOT/.git" ]; then
    git clone --filter=blob:none --no-checkout "$HY_WORLD_REPOSITORY" "$HY_WORLD_ROOT"
elif [ -n "$(git -C "$HY_WORLD_ROOT" status --porcelain --ignore-submodules=all)" ]; then
    echo "Refusing to overwrite dirty WorldMirror source: $HY_WORLD_ROOT" >&2
    exit 3
fi
if ! git -C "$HY_WORLD_ROOT" rev-parse --verify "$HY_WORLD_COMMIT^{commit}" >/dev/null 2>&1; then
    git -C "$HY_WORLD_ROOT" fetch --depth 1 origin "$HY_WORLD_COMMIT"
fi
git -C "$HY_WORLD_ROOT" checkout --detach "$HY_WORLD_COMMIT"

echo "[2/7] Create isolated Python and CUDA 12.8 environment"
if [ ! -x "$ENV_DIR/bin/python" ]; then
    "$CONDA_ROOT/bin/conda" create -y -p "$ENV_DIR" \
        "python=$WORLDMIRROR_PYTHON_VERSION" pip setuptools wheel ninja cmake
fi
"$CONDA_ROOT/bin/conda" install -y -p "$ENV_DIR" \
    -c nvidia/label/cuda-12.8.0 \
    "cuda-nvcc=$CUDA_TOOLKIT_VERSION" \
    "cuda-cudart-dev=$CUDA_TOOLKIT_VERSION" \
    "cuda-libraries-dev=$CUDA_TOOLKIT_VERSION"
# The HY-World gsplat source expects the header-only GLM library.  The upstream
# vendored directory does not contain those headers, so keep them in the
# isolated environment instead of modifying the pinned source checkout.
"$CONDA_ROOT/bin/conda" install -y -p "$ENV_DIR" -c conda-forge \
    "glm=$WORLDMIRROR_GLM_VERSION"

export CUDA_HOME="$ENV_DIR"
export PATH="$CUDA_HOME/bin:$PATH"
export TORCH_CUDA_ARCH_LIST="${TARGET_CUDA_ARCH:-8.0}"
export MAX_JOBS="${MAX_JOBS:-8}"

echo "[3/7] Install PyTorch and official WorldMirror requirements"
"$ENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel packaging ninja
"$ENV_DIR/bin/python" -m pip install \
    --index-url "https://download.pytorch.org/whl/$PYTORCH_CUDA_INDEX" \
    "torch==$WORLDMIRROR_PYTORCH_VERSION" \
    "torchvision==$WORLDMIRROR_TORCHVISION_VERSION"

# The upstream file names the source distribution `cupy`, which attempts a
# local source build.  NVIDIA CUDA 12 deployments should use CuPy's official
# binary wheel instead.  Its pinned `decord` wheel is reported as unsupported
# by modern pip on Python 3.11 and worldrecon does not import it (video input is
# handled by OpenCV), so omit it from this reconstruction-only environment.
"$ENV_DIR/bin/python" -m pip install \
    "cupy-cuda12x==$WORLDMIRROR_CUPY_VERSION"
worldrecon_requirements="$(mktemp "$CACHE_ROOT/tmp/worldmirror-requirements.XXXXXX")"
trap 'rm -f -- "$worldrecon_requirements"' EXIT
grep -vE '^(cupy|decord)==' "$HY_WORLD_ROOT/requirements.txt" > "$worldrecon_requirements"
"$ENV_DIR/bin/python" -m pip install -r "$worldrecon_requirements"
"$ENV_DIR/bin/python" -m pip install \
    "modelscope==$WORLDMIRROR_MODELSCOPE_VERSION" \
    "moviepy==$WORLDMIRROR_MOVIEPY_VERSION"

echo "[4/7] Install gsplat and FlashAttention-2"
# HY-World recommends this renderer variant.  It is part of the pinned
# HY-World source revision and avoids relying on a moving gsplat branch.
"$ENV_DIR/bin/python" -m pip install --no-build-isolation \
    "$HY_WORLD_ROOT/hyworld2/worldgen/third_party/gsplat_maskgaussian"
"$ENV_DIR/bin/python" -m pip install --no-build-isolation \
    "flash-attn==$WORLDMIRROR_FLASH_ATTN_VERSION"

echo "[5/7] Download only the WorldMirror checkpoint from the official ModelScope mirror"
"$ENV_DIR/bin/modelscope" download "$WORLDMIRROR_MODELSCOPE_REPOSITORY" \
    --include "$WORLDMIRROR_MODEL_SUBFOLDER/*" \
    --local-dir "$MODEL_ROOT" \
    --max-workers 4

# `sky_mask_source=auto` falls back to this ONNX model.  Fetch and verify it at
# setup time so concurrent workers never race on an implicit runtime download.
skyseg_path="$HY_WORLD_ROOT/skyseg.onnx"
if ! printf '%s  %s\n' "$WORLDMIRROR_SKYSEG_SHA256" "$skyseg_path" \
    | sha256sum --check --status 2>/dev/null; then
    skyseg_partial="$skyseg_path.partial"
    curl --fail --location --retry 3 --output "$skyseg_partial" \
        "$WORLDMIRROR_SKYSEG_URL"
    printf '%s  %s\n' "$WORLDMIRROR_SKYSEG_SHA256" "$skyseg_partial" \
        | sha256sum --check --status
    mv -f -- "$skyseg_partial" "$skyseg_path"
fi

echo "[6/7] Verify imports, model files, and CUDA"
PYTHONPATH="$HY_WORLD_ROOT" "$ENV_DIR/bin/python" - \
    "$MODEL_ROOT/$WORLDMIRROR_MODEL_SUBFOLDER" <<'PY'
import sys
from pathlib import Path

import cupy
import flash_attn
import gsplat
import moviepy.editor
import torch
from hyworld2.worldrecon.pipeline import WorldMirrorPipeline

model_dir = Path(sys.argv[1])
if not (model_dir / "model.safetensors").is_file():
    raise SystemExit(f"missing model weights: {model_dir}")
if not ((model_dir / "config.yaml").is_file() or (model_dir / "config.json").is_file()):
    raise SystemExit(f"missing model config: {model_dir}")
if not torch.cuda.is_available():
    raise SystemExit("PyTorch cannot access CUDA")
print("torch:", torch.__version__, "CUDA:", torch.version.cuda)
print("GPU:", torch.cuda.get_device_name(0))
print("gsplat:", getattr(gsplat, "__version__", "installed"))
print("cupy:", cupy.__version__)
print("flash_attn:", getattr(flash_attn, "__version__", "installed"))
print("pipeline:", WorldMirrorPipeline.__name__)
PY

echo "[7/7] Check Python dependency consistency"
"$ENV_DIR/bin/python" -m pip check

printf '\nWorldMirror environment ready.\nEnvironment: %s\nSource: %s\nModel: %s\n' \
    "$ENV_DIR" "$HY_WORLD_ROOT" "$MODEL_ROOT/$WORLDMIRROR_MODEL_SUBFOLDER"
