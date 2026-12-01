#!/usr/bin/env bash
# Explicit experiment entry only. Never changes a worker, App or production env.
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "Usage: GPU=1 scripts/run_indoor_experiment.sh VIDEO.mp4 NEW_JOB_DIRECTORY" >&2
    exit 2
fi
if [[ ! ${GPU:-} =~ ^[0-5]$ ]]; then
    echo "An owned GPU 0-5 is required; GPU 6/7 are forbidden." >&2
    exit 2
fi

export OOOSPLAT_MAIN_MAP_MATCHING_PROFILE=exhaustive-then-sequential-v1
export OOOSPLAT_LIGHTGLUE_PROFILE=same-sift-verified-rescue-v1
export OOOSPLAT_LIGHTGLUE_RUNTIME=${OOOSPLAT_LIGHTGLUE_RUNTIME:-/data1/axzt/toolchains/indoor-lightglue-eb42fee2}
export OOOSPLAT_LIGHTGLUE_PYTHON=${OOOSPLAT_LIGHTGLUE_PYTHON:-/data/axzt/venvs/worldmirror-refine/bin/python}
export OOOSPLAT_VIDEO_GEOMETRY_PYTHON=${OOOSPLAT_VIDEO_GEOMETRY_PYTHON:-/data/axzt/projects/gsplat-ooosplat-large-datasets/.venv/geometry/bin/python}
export OOOSPLAT_MAIN_MAP_IMAGES=500
export OOOSPLAT_QUALITY=balanced
unset OOOSPLAT_BALANCED_MAX_SPLATS OOOSPLAT_PIPELINE_CONFIG

script_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
experiment_data_root=${OOOSPLAT_DATA_ROOT:-/data1/axzt/3dgs_app}
exec flock --nonblock --shared "$experiment_data_root/locks/scene-accuracy.lock" \
    flock --nonblock --exclusive "$experiment_data_root/stage5/gpu-locks/gpu-$GPU.lock" \
    bash "$script_directory/run_ooosplat.sh" "$1" "$2"
