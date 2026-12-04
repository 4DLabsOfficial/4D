#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
DEPS_ROOT="${DEPS_ROOT:-$DATA_ROOT/projects/3dgs-deps}"
BASE_ENV="${GSPLAT_ENV_DIR:-$DATA_ROOT/conda_envs/gsplat-ppisp}"
REFINE_ENV="${WORLDMIRROR_REFINE_ENV_DIR:-$DATA_ROOT/venvs/worldmirror-refine}"
REFINE_ROOT="${WORLDMIRROR_REFINE_REPO:-$DEPS_ROOT/HunyuanWorld-Mirror}"
PYCOLMAP_SOURCE_ROOT="${WORLDMIRROR_PYCOLMAP_SOURCE_ROOT:-$DEPS_ROOT/pycolmap-rmbrualla}"
PYCOLMAP2_ROOT="${WORLDMIRROR_PYCOLMAP_ROOT:-$DEPS_ROOT/pycolmap2-rmbrualla}"
CACHE_ROOT="${WORLDMIRROR_REFINE_CACHE_ROOT:-$DATA_ROOT/.cache/worldmirror-refine}"

case "$DATA_ROOT:$DEPS_ROOT:$BASE_ENV:$REFINE_ENV:$REFINE_ROOT:$PYCOLMAP2_ROOT:$CACHE_ROOT" in
    /data/*:/data/*:/data/*:/data/*:/data/*:/data/*:/data/*) ;;
    *)
        echo "WorldMirror refinement sources, environment, and cache must stay below /data" >&2
        exit 2
        ;;
esac
if [ ! -x "$BASE_ENV/bin/python" ]; then
    echo "Run scripts/bootstrap_a100.sh first: $BASE_ENV/bin/python is missing" >&2
    exit 2
fi

mkdir -p "$DEPS_ROOT" "$CACHE_ROOT/pip" "$CACHE_ROOT/tmp" "$CACHE_ROOT/torch_extensions"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export TMPDIR="$CACHE_ROOT/tmp"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export PYTHONNOUSERSITE=1

echo "[1/4] Fetch pinned official WorldMirror refinement source"
if [ ! -d "$REFINE_ROOT/.git" ]; then
    git clone --filter=blob:none --no-checkout "$WORLDMIRROR_REFINE_REPOSITORY" "$REFINE_ROOT"
elif [ -n "$(git -C "$REFINE_ROOT" status --porcelain --ignore-submodules=all)" ]; then
    echo "Refusing to overwrite dirty refinement source: $REFINE_ROOT" >&2
    exit 3
fi
if ! git -C "$REFINE_ROOT" rev-parse --verify \
    "$WORLDMIRROR_REFINE_COMMIT^{commit}" >/dev/null 2>&1; then
    git -C "$REFINE_ROOT" fetch --depth 1 origin "$WORLDMIRROR_REFINE_COMMIT"
fi
git -C "$REFINE_ROOT" checkout --detach "$WORLDMIRROR_REFINE_COMMIT"

echo "[2/4] Prepare the pure-Python COLMAP reader under the pycolmap2 name"
if [ ! -f "$PYCOLMAP2_ROOT/pycolmap2/__init__.py" ]; then
    if [ ! -d "$PYCOLMAP_SOURCE_ROOT/.git" ]; then
        git clone --filter=blob:none --no-checkout \
            "$WORLDMIRROR_PYCOLMAP_REPOSITORY" "$PYCOLMAP_SOURCE_ROOT"
    elif [ -n "$(git -C "$PYCOLMAP_SOURCE_ROOT" status --porcelain)" ]; then
        echo "Refusing to overwrite dirty pycolmap reader source: $PYCOLMAP_SOURCE_ROOT" >&2
        exit 3
    fi
    if ! git -C "$PYCOLMAP_SOURCE_ROOT" rev-parse --verify \
        "$WORLDMIRROR_PYCOLMAP_COMMIT^{commit}" >/dev/null 2>&1; then
        git -C "$PYCOLMAP_SOURCE_ROOT" fetch --depth 1 origin "$WORLDMIRROR_PYCOLMAP_COMMIT"
    fi
    git -C "$PYCOLMAP_SOURCE_ROOT" checkout --detach "$WORLDMIRROR_PYCOLMAP_COMMIT"
    mkdir -p "$PYCOLMAP2_ROOT"
    cp -a "$PYCOLMAP_SOURCE_ROOT/pycolmap" "$PYCOLMAP2_ROOT/pycolmap2"
fi

echo "[3/4] Create an isolated compatibility layer over the pinned gsplat environment"
if [ ! -x "$REFINE_ENV/bin/python" ]; then
    "$BASE_ENV/bin/python" -m venv --system-site-packages "$REFINE_ENV"
fi
"$REFINE_ENV/bin/python" -m pip install --upgrade pip
"$REFINE_ENV/bin/python" -m pip install \
    "numpy==1.26.4" \
    "decorator==4.4.2" \
    "moviepy==1.0.3" \
    "plyfile==1.0.3" \
    "einops==0.8.2" \
    "colorspacious==1.1.2"

echo "[4/4] Verify the official trainer and its isolated imports"
TRAINER_ROOT="$REFINE_ROOT/submodules/gsplat/examples"
PYTHONPATH="$PYCOLMAP2_ROOT:$TRAINER_ROOT" "$REFINE_ENV/bin/python" - <<'PY'
import numpy
import pycolmap2
import torch
from gsplat.strategy import DefaultStrategy
from simple_trainer_worldmirror import Config

assert numpy.__version__ == "1.26.4"
assert Config().max_steps == 3000
assert isinstance(Config().strategy, DefaultStrategy)
assert torch.cuda.is_available()
print("torch:", torch.__version__, "CUDA:", torch.version.cuda)
print("GPU:", torch.cuda.get_device_name(0))
print("official WorldMirror gsplat trainer: ready")
print("pycolmap2:", pycolmap2.__file__)
PY

printf '\nWorldMirror refinement ready.\nEnvironment: %s\nTrainer: %s\npycolmap2: %s\n' \
    "$REFINE_ENV" "$REFINE_ROOT" "$PYCOLMAP2_ROOT"
