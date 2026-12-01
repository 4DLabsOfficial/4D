#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec /data/axzt/conda_envs/gsplat-service/bin/python -u \
  "$repo_dir/scripts/ooosplat_pipeline.py" "$@"
