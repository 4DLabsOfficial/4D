#!/usr/bin/env bash
set -euo pipefail

# Build an isolated experimental CLI from the pinned upstream source. Never
# change the official submodule checkout or the production runtime binary.
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source_dir="$repo_dir/third_party/ooosplat"
wrapper_dir="$repo_dir/tools/ooosplat-headless"
patch_file="$repo_dir/scripts/patches/ooosplat-060-dynamic-frames.patch"
build_root="${1:?usage: build_ooosplat_dynamic_cli.sh EMPTY_BUILD_DIRECTORY}"
if [[ -e "$build_root" ]] && [[ -n "$(find "$build_root" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  echo "build directory must be new or empty: $build_root" >&2
  exit 2
fi
mkdir -p "$build_root"
mkdir -p "$build_root/third_party/ooosplat" "$build_root/tools/ooosplat-headless"
rsync -a --exclude=.git "$source_dir/" "$build_root/third_party/ooosplat/"
rsync -a "$wrapper_dir/" "$build_root/tools/ooosplat-headless/"
(cd "$build_root/third_party/ooosplat" && git apply --check --recount "$patch_file" && git apply --recount "$patch_file")

export PATH="/data1/axzt/toolchains/ooosplat-060-rust/prefix/bin:$PATH"
export CARGO_HOME="/data1/axzt/toolchains/ooosplat-full/cargo"
export CARGO_TARGET_DIR="$build_root/target"
cargo build --locked --release --jobs 12 --manifest-path "$build_root/tools/ooosplat-headless/Cargo.toml" --bin splatstudio-linux-cuda-health
binary="$CARGO_TARGET_DIR/release/splatstudio-linux-cuda-health"
sha256sum "$binary"
echo "Dynamic experimental CLI: $binary"
