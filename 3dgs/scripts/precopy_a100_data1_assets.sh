#!/usr/bin/env bash
# Owned research data only. Never migrate the unrelated lingbot-vla model.
set -Eeuo pipefail

if [ "$(findmnt -n -o TARGET -T /data1)" != /data1 ]; then
    echo "/data1 is not mounted; refusing to copy onto the root filesystem" >&2
    exit 2
fi

owned_paths=(
    3dgs_compare
    3dgs_experiments
    3dgs_external_e2e
    3dgs_jobs
    3dgs_stage4_validation_20260926
    3dgs_stage_inputs
    3dgs_stage_validation
    3dgs_test_validation
    models/COLMAP
    models/HY-World-2.0
    models/VGGT-1B
    models/VGGT-1B-parallel
    models/VGGT-Omega
    .cache/scene-hybrid
    .cache/scene-accuracy
    .cache/worldmirror-refine
    .cache/worldmirror-test
    .cache/gsplat-service
)

if [ "${1:-}" = --list ]; then
    printf '%s\n' "${owned_paths[@]}"
    exit 0
fi

for relative in "${owned_paths[@]}"; do
    source_path="/data/3dgs/$relative"
    target_path="/data1/3dgs/$relative"
    if [ -L "$source_path" ]; then
        if [ "$(realpath -- "$source_path")" != "$target_path" ]; then
            echo "Unexpected source symlink: $source_path" >&2
            exit 3
        fi
        continue
    fi
    if [ ! -d "$source_path" ]; then
        echo "Skipping missing owned directory: $source_path"
        continue
    fi
    sudo -n install -d -m 0750 -o developer -g developer "$(dirname -- "$target_path")"
    echo "Copying $source_path -> $target_path"
    sudo -n rsync -aH --numeric-ids --stats "$source_path/" "$target_path/"
done
