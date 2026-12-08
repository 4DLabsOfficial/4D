#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
DEPS_ROOT="${DEPS_ROOT:-$DATA_ROOT/projects/3dgs-deps}"
ENV_DIR="${ENV_DIR:-$DATA_ROOT/conda_envs/gsplat-ppisp}"
CACHE_ROOT="${CACHE_ROOT:-$DATA_ROOT/.cache/gsplat-ppisp}"
CONDA_ROOT="${CONDA_ROOT:-/home/developer/miniconda3}"

GSPLAT_ROOT="${GSPLAT_ROOT:-$DEPS_ROOT/gsplat}"
PPISP_ROOT="${PPISP_ROOT:-$DEPS_ROOT/ppisp}"
GRAPHDECO_ROOT="${GRAPHDECO_ROOT:-$DEPS_ROOT/gaussian-splatting}"

case "$DATA_ROOT" in
    /data/*) ;;
    *)
        echo "DATA_ROOT must be located below /data: $DATA_ROOT" >&2
        exit 2
        ;;
esac

if [ ! -f "$CONDA_ROOT/etc/profile.d/conda.sh" ]; then
    echo "Conda activation script not found: $CONDA_ROOT/etc/profile.d/conda.sh" >&2
    exit 2
fi

mkdir -p \
    "$DEPS_ROOT" \
    "$(dirname -- "$ENV_DIR")" \
    "$CACHE_ROOT/conda_pkgs" \
    "$CACHE_ROOT/pip" \
    "$CACHE_ROOT/tmp" \
    "$CACHE_ROOT/torch_extensions" \
    "$CACHE_ROOT/cuda"

export CONDA_PKGS_DIRS="$CACHE_ROOT/conda_pkgs"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export TMPDIR="$CACHE_ROOT/tmp"
export TORCH_EXTENSIONS_DIR="$CACHE_ROOT/torch_extensions"
export CUDA_CACHE_PATH="$CACHE_ROOT/cuda"
export PYTHONNOUSERSITE=1

clone_at_commit() {
    local repository="$1"
    local destination="$2"
    local commit="$3"
    local with_submodules="${4:-0}"
    local newly_cloned=0

    if [ ! -d "$destination/.git" ]; then
        git clone --filter=blob:none --no-checkout "$repository" "$destination"
        newly_cloned=1
    fi

    if [ "$newly_cloned" = "0" ] && \
        [ -n "$(git -C "$destination" status --porcelain --ignore-submodules=all)" ]; then
        echo "Refusing to overwrite a dirty dependency tree: $destination" >&2
        exit 3
    fi

    if ! git -C "$destination" rev-parse --verify "$commit^{commit}" >/dev/null 2>&1; then
        git -C "$destination" fetch --depth 1 origin "$commit"
    fi
    git -C "$destination" checkout --detach "$commit"
    if [ "$with_submodules" = "1" ]; then
        git -C "$destination" submodule sync --recursive
        git -C "$destination" submodule update --init --recursive
    fi
}

echo "[1/6] Fetch pinned sources"
clone_at_commit "$GSPLAT_REPOSITORY" "$GSPLAT_ROOT" "$GSPLAT_COMMIT" 1
clone_at_commit "$PPISP_REPOSITORY" "$PPISP_ROOT" "$PPISP_COMMIT"
clone_at_commit "$GRAPHDECO_REPOSITORY" "$GRAPHDECO_ROOT" "$GRAPHDECO_COMMIT"

set +u
source "$CONDA_ROOT/etc/profile.d/conda.sh"
set -u

echo "[2/6] Create the data-disk Conda environment"
if [ ! -x "$ENV_DIR/bin/python" ]; then
    conda create -y -p "$ENV_DIR" \
        "python=$PYTHON_VERSION" pip setuptools wheel ninja cmake
fi

conda install -y -p "$ENV_DIR" \
    -c "nvidia/label/cuda-${CUDA_TOOLKIT_VERSION}.0" \
    "cuda-nvcc=$CUDA_TOOLKIT_VERSION" \
    "cuda-cudart-dev=$CUDA_TOOLKIT_VERSION" \
    "cuda-libraries-dev=$CUDA_TOOLKIT_VERSION"

set +u
conda activate "$ENV_DIR"
set -u

export CUDA_HOME="$ENV_DIR"
export PATH="$CUDA_HOME/bin:$PATH"
TARGET_CUDA_ARCH="${TARGET_CUDA_ARCH:-8.0}"
export TORCH_CUDA_ARCH_LIST="$TARGET_CUDA_ARCH"
# This pipeline rasterizes RGB during training and RGB+depth for trajectory
# videos. Restrict AOT template instantiations to those two channel counts;
# gsplat's unrestricted default also builds many unrelated counts up to 513.
GSPLAT_NUM_CHANNELS="${GSPLAT_NUM_CHANNELS:-3,4}"
export NUM_CHANNELS="$GSPLAT_NUM_CHANNELS"

echo "[3/6] Install PyTorch and Python dependencies"
python -m pip install --upgrade pip setuptools wheel packaging ninja
python -m pip install \
    --index-url "https://download.pytorch.org/whl/$PYTORCH_CUDA_INDEX" \
    "torch==$PYTORCH_VERSION" \
    "torchvision==$TORCHVISION_VERSION"

python -m pip install \
    "pycolmap==$PYCOLMAP_VERSION" \
    "viser" \
    "imageio[ffmpeg]>=2.37.2" \
    "numpy>=2.0,<3.0" \
    "scipy" \
    "scikit-learn" \
    "tqdm" \
    "torchmetrics==1.8.2" \
    "opencv-python-headless" \
    "tyro>=0.8.8,!=1.0.9,!=1.0.10" \
    "Pillow" \
    "piexif" \
    "tensorboard" \
    "tensorly" \
    "pyyaml" \
    "matplotlib" \
    "splines"

python -m pip install \
    "git+$NERFVIEW_REPOSITORY@$NERFVIEW_COMMIT"
python -m pip install --no-build-isolation \
    "git+$FUSED_SSIM_REPOSITORY@$FUSED_SSIM_COMMIT"

echo "[4/6] Install PPISP and gsplat from the pinned data-disk sources"
python -m pip install --no-build-isolation -e "$PPISP_ROOT"
BUILD_EXPERIMENTAL=0 python -m pip install --no-build-isolation -e "$GSPLAT_ROOT"

echo "[5/6] Verify the training installation"
python -m pip check
python - <<'PY'
import torch
import gsplat
import ppisp

print("torch:", torch.__version__)
print("torch CUDA:", torch.version.cuda)
print("gsplat:", gsplat.__version__)
print("ppisp:", getattr(ppisp, "__version__", "installed"))
print("CUDA available:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("GPU:", torch.cuda.get_device_name(0))
PY

echo "[6/6] Install isolated CUDA PyCOLMAP SfM environment"
DATA_ROOT="$DATA_ROOT" \
CONDA_ROOT="$CONDA_ROOT" \
CACHE_ROOT="$CACHE_ROOT" \
    bash "$SCRIPT_DIR/bootstrap_sfm_a100.sh"

printf '\nDeployment complete.\nEnvironment: %s\ngsplat: %s\nPPISP: %s\n' \
    "$ENV_DIR" "$GSPLAT_ROOT" "$PPISP_ROOT"
