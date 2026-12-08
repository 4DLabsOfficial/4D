#!/usr/bin/env bash
set -Eeuo pipefail

# Build an isolated COLMAP 4.2 + PyCOLMAP toolchain whose Ceres backend has
# both CUDA dense solvers and cuDSS sparse solvers.  Nothing below replaces the
# system or production COLMAP installations.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
TOOLCHAIN_ROOT="${COLMAP42_CUDSS_ROOT:-$DATA_ROOT/toolchains/colmap4-ceres-cudss}"
PREFIX="$TOOLCHAIN_ROOT/prefix"
VENV="$TOOLCHAIN_ROOT/venv"
SOURCE_ROOT="$TOOLCHAIN_ROOT/src"
BUILD_ROOT="$TOOLCHAIN_ROOT/build"
LOG_ROOT="$TOOLCHAIN_ROOT/logs"
BUILD_DEPENDENCY_PREFIX="$TOOLCHAIN_ROOT/build-deps"
CUDA_PREFIX="${CUDA_PREFIX:-$DATA_ROOT/conda_envs/gsplat-ppisp}"
DEPENDENCY_PREFIX="${COLMAP42_DEPENDENCY_PREFIX:-$DATA_ROOT/conda_envs/colmap4}"
BOOTSTRAP_PYTHON="${BOOTSTRAP_PYTHON:-$DATA_ROOT/venvs/pycolmap-cuda12-4.2/bin/python}"
CONDA_EXE="${CONDA_EXE:-/home/developer/miniconda3/bin/conda}"
BUILD_JOBS="${BUILD_JOBS:-16}"

case "$TOOLCHAIN_ROOT" in
    /data/*) ;;
    *) echo "COLMAP42_CUDSS_ROOT must be below /data: $TOOLCHAIN_ROOT" >&2; exit 2 ;;
esac
for executable in "$CUDA_PREFIX/bin/nvcc" "$BOOTSTRAP_PYTHON" "$CONDA_EXE" cmake ninja git; do
    if ! command -v "$executable" >/dev/null 2>&1 && [ ! -x "$executable" ]; then
        echo "Required build executable is unavailable: $executable" >&2
        exit 2
    fi
done
if ! [[ "$BUILD_JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "BUILD_JOBS must be a positive integer" >&2
    exit 2
fi

mkdir -p "$PREFIX/include" "$PREFIX/lib/cmake/cudss" \
    "$SOURCE_ROOT" "$BUILD_ROOT" "$LOG_ROOT"

if [ ! -x "$VENV/bin/python" ]; then
    "$BOOTSTRAP_PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install \
    "numpy<2.3" "scikit-build-core>=0.11" "pybind11==3.0.4" \
    "nvidia-cudss-cu12==$CUDSS_PYTHON_PACKAGE_VERSION"

CUDSS_SITE="$($VENV/bin/python - <<'PY'
from pathlib import Path
import nvidia

root = Path(next(iter(nvidia.__path__))) / "cu12"
if not (root / "include" / "cudss.h").is_file():
    raise SystemExit("nvidia-cudss-cu12 did not install cudss.h")
if not (root / "lib" / "libcudss.so.0").is_file():
    raise SystemExit("nvidia-cudss-cu12 did not install libcudss.so.0")
print(root)
PY
)"
cp -a "$CUDSS_SITE/include/." "$PREFIX/include/"
cp -a "$CUDSS_SITE/lib/libcudss"*.so* "$PREFIX/lib/"
ln -sfn libcudss.so.0 "$PREFIX/lib/libcudss.so"
install -m 0644 "$SCRIPT_DIR/cmake/cudss-config.cmake" \
    "$PREFIX/lib/cmake/cudss/cudss-config.cmake"
install -m 0644 "$SCRIPT_DIR/cmake/cudss-config-version.cmake" \
    "$PREFIX/lib/cmake/cudss/cudss-config-version.cmake"

if [ ! -f "$BUILD_DEPENDENCY_PREFIX/include/boost/version.hpp" ]; then
    "$CONDA_EXE" create --yes --prefix "$BUILD_DEPENDENCY_PREFIX" \
        --channel conda-forge \
        "libboost-headers=$COLMAP42_BOOST_HEADERS_VERSION"
fi
if [ ! -f "$BUILD_DEPENDENCY_PREFIX/include/GL/gl.h" ]; then
    "$CONDA_EXE" install --yes --prefix "$BUILD_DEPENDENCY_PREFIX" \
        --channel conda-forge \
        "libgl-devel=1.7.0" "libglx-devel=1.7.0" "libopengl-devel=1.7.0"
fi

fetch_revision() {
    local repository="$1"
    local revision="$2"
    local directory="$3"
    if [ ! -d "$directory/.git" ]; then
        git clone --filter=blob:none "$repository" "$directory"
    fi
    git -C "$directory" fetch --depth 1 origin "$revision"
    git -C "$directory" checkout --detach "$revision"
    git -C "$directory" submodule update --init --recursive --depth 1
    if [ "$(git -C "$directory" rev-parse HEAD)" != "$revision" ]; then
        echo "Unable to pin $directory to $revision" >&2
        exit 3
    fi
}

fetch_revision "$CERES_CUDSS_REPOSITORY" "$CERES_CUDSS_COMMIT" \
    "$SOURCE_ROOT/ceres-solver"
fetch_revision "$COLMAP42_REPOSITORY" "$COLMAP42_COMMIT" \
    "$SOURCE_ROOT/colmap"

COLMAP_FAISS_PATCH="$SCRIPT_DIR/patches/colmap42-faiss-search-parameters.patch"
if git -C "$SOURCE_ROOT/colmap" apply --reverse --check "$COLMAP_FAISS_PATCH" \
    >/dev/null 2>&1; then
    printf 'COLMAP FAISS ABI-isolation patch is already applied.\n'
elif git -C "$SOURCE_ROOT/colmap" apply --check "$COLMAP_FAISS_PATCH"; then
    git -C "$SOURCE_ROOT/colmap" apply "$COLMAP_FAISS_PATCH"
else
    echo "COLMAP FAISS ABI-isolation patch does not apply cleanly" >&2
    exit 3
fi

COMMON_PREFIX_PATH="$PREFIX;$BUILD_DEPENDENCY_PREFIX;$DEPENDENCY_PREFIX;$CUDA_PREFIX"
COMMON_RPATH="$PREFIX/lib;$PREFIX/thirdparty;$DEPENDENCY_PREFIX/lib;$CUDA_PREFIX/lib;$CUDA_PREFIX/targets/x86_64-linux/lib"

cmake -S "$SOURCE_ROOT/ceres-solver" -B "$BUILD_ROOT/ceres" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DCMAKE_PREFIX_PATH="$COMMON_PREFIX_PATH" \
    -DCMAKE_INSTALL_RPATH="$COMMON_RPATH" \
    -DCMAKE_CUDA_COMPILER="$CUDA_PREFIX/bin/nvcc" \
    -DCUDAToolkit_ROOT="$CUDA_PREFIX" \
    -Dcudss_DIR="$PREFIX/lib/cmake/cudss" \
    -DWITH_CUDA=default \
    -DWITH_SUITESPARSE=ON \
    -DBUILD_SHARED_LIBS=ON \
    -DBUILD_TESTING=OFF \
    -DBUILD_EXAMPLES=OFF \
    -DBUILD_BENCHMARKS=OFF \
    2>&1 | tee "$LOG_ROOT/ceres-configure.log"
cmake --build "$BUILD_ROOT/ceres" --parallel "$BUILD_JOBS" \
    2>&1 | tee "$LOG_ROOT/ceres-build.log"
cmake --install "$BUILD_ROOT/ceres" 2>&1 | tee "$LOG_ROOT/ceres-install.log"

if grep -qE '^#define CERES_NO_(CUDA|CUDSS)' "$PREFIX/include/ceres/internal/config.h"; then
    echo "Built Ceres still disables CUDA or cuDSS" >&2
    exit 4
fi
if ! LD_LIBRARY_PATH="$COMMON_RPATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    ldd "$PREFIX/lib/libceres.so" | grep -q 'libcudss.so'; then
    echo "Built Ceres is not linked to cuDSS" >&2
    exit 4
fi

cmake -S "$SOURCE_ROOT/colmap" -B "$BUILD_ROOT/colmap" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DCMAKE_PREFIX_PATH="$COMMON_PREFIX_PATH" \
    -DCMAKE_INSTALL_RPATH="$COMMON_RPATH" \
    -DCMAKE_CUDA_COMPILER="$CUDA_PREFIX/bin/nvcc" \
    -DCUDAToolkit_ROOT="$CUDA_PREFIX" \
    -DCeres_DIR="$PREFIX/lib/cmake/Ceres" \
    -Dcudss_DIR="$PREFIX/lib/cmake/cudss" \
    -DCUDA_ENABLED=ON \
    -DCASPAR_ENABLED=OFF \
    -DGUI_ENABLED=OFF \
    -DMVS_ENABLED=OFF \
    -DOPENGL_ENABLED=OFF \
    -DONNX_ENABLED=OFF \
    -DTESTS_ENABLED=OFF \
    -DCGAL_ENABLED=OFF \
    -DBUILD_SHARED_LIBS=ON \
    2>&1 | tee "$LOG_ROOT/colmap-configure.log"
cmake --build "$BUILD_ROOT/colmap" --parallel "$BUILD_JOBS" \
    2>&1 | tee "$LOG_ROOT/colmap-build.log"
cmake --install "$BUILD_ROOT/colmap" 2>&1 | tee "$LOG_ROOT/colmap-install.log"

export CMAKE_PREFIX_PATH="$COMMON_PREFIX_PATH"
PYBIND11_CMAKE_DIR="$("$VENV/bin/python" -m pybind11 --cmakedir)"
export CMAKE_ARGS="-DCMAKE_PREFIX_PATH=$COMMON_PREFIX_PATH -DCMAKE_INSTALL_RPATH=$COMMON_RPATH -DCUDAToolkit_ROOT=$CUDA_PREFIX -DCeres_DIR=$PREFIX/lib/cmake/Ceres -Dcudss_DIR=$PREFIX/lib/cmake/cudss -Dcolmap_DIR=$PREFIX/share/colmap -Dpybind11_DIR=$PYBIND11_CMAKE_DIR -DGENERATE_STUBS=OFF"
export LD_LIBRARY_PATH="$COMMON_RPATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$VENV/bin/python" -m pip install --no-build-isolation --no-deps --force-reinstall \
    "$SOURCE_ROOT/colmap" 2>&1 | tee "$LOG_ROOT/pycolmap-build.log"

"$VENV/bin/python" -u "$SCRIPT_DIR/verify_colmap42_cudss.py" \
    --colmap "$PREFIX/bin/colmap" \
    --toolchain-root "$TOOLCHAIN_ROOT" \
    2>&1 | tee "$LOG_ROOT/verify.log"

printf 'COLMAP 4.2 CUDA+cuDSS toolchain ready.\nPython: %s\nCOLMAP: %s\n' \
    "$VENV/bin/python" "$PREFIX/bin/colmap"
