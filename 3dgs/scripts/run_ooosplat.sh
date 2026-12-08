#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec /data/3dgs/conda_envs/gsplat-service/bin/python -u \
  "$repo_dir/scripts/ooosplat_pipeline.py" "$@"
