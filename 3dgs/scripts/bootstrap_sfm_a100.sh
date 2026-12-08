#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
CONDA_ROOT="${CONDA_ROOT:-/home/developer/miniconda3}"
SFM_ENV_DIR="${SFM_ENV_DIR:-$DATA_ROOT/venvs/pycolmap-cuda12-4.2}"
CACHE_ROOT="${CACHE_ROOT:-$DATA_ROOT/.cache/gsplat-ppisp}"
VOCAB_TREE_PATH="${SFM_VOCAB_TREE_PATH:-$DATA_ROOT/models/COLMAP/$COLMAP_VOCAB_TREE_FILENAME}"

case "$SFM_ENV_DIR" in
    /data/*) ;;
    *)
        echo "SFM_ENV_DIR must be located below /data: $SFM_ENV_DIR" >&2
        exit 2
        ;;
esac

if [ ! -x "$CONDA_ROOT/bin/conda" ]; then
    echo "Conda not found: $CONDA_ROOT/bin/conda" >&2
    exit 2
fi

mkdir -p \
    "$(dirname -- "$SFM_ENV_DIR")" \
    "$(dirname -- "$VOCAB_TREE_PATH")" \
    "$CACHE_ROOT/pip"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export PYTHONNOUSERSITE=1

if [ ! -x "$SFM_ENV_DIR/bin/python" ]; then
    "$CONDA_ROOT/bin/conda" create -y -p "$SFM_ENV_DIR" "python=$PYTHON_VERSION" pip
fi

"$SFM_ENV_DIR/bin/python" -m pip install --upgrade pip
"$SFM_ENV_DIR/bin/python" -m pip install \
    "$PYCOLMAP_CUDA_PACKAGE==$PYCOLMAP_VERSION"

if [ ! -f "$VOCAB_TREE_PATH" ]; then
    vocab_tree_temp="$(mktemp "${VOCAB_TREE_PATH}.tmp.XXXXXX")"
    curl -fsSL "$COLMAP_VOCAB_TREE_URL" -o "$vocab_tree_temp"
    printf '%s  %s\n' "$COLMAP_VOCAB_TREE_SHA256" "$vocab_tree_temp" \
        | sha256sum -c -
    mv -- "$vocab_tree_temp" "$VOCAB_TREE_PATH"
fi
printf '%s  %s\n' "$COLMAP_VOCAB_TREE_SHA256" "$VOCAB_TREE_PATH" \
    | sha256sum -c -

"$SFM_ENV_DIR/bin/python" - "$PYCOLMAP_VERSION" <<'PY'
import sys

import pycolmap

expected = sys.argv[1]
if pycolmap.__version__ != expected:
    raise SystemExit(f"expected pycolmap {expected}, got {pycolmap.__version__}")
if not pycolmap.has_cuda:
    raise SystemExit("installed PyCOLMAP package does not have CUDA support")
for api in ("extract_features", "match_sequential", "global_mapping"):
    if not hasattr(pycolmap, api):
        raise SystemExit(f"PyCOLMAP is missing required API: {api}")
print(f"pycolmap: {pycolmap.__version__}")
print(f"CUDA enabled: {pycolmap.has_cuda}")
PY

printf 'SfM environment ready: %s\n' "$SFM_ENV_DIR"
printf 'FAISS vocabulary tree ready: %s\n' "$VOCAB_TREE_PATH"
