#!/usr/bin/env bash
# Compile the verified offline model into the Swift package, not into user data.
set -euo pipefail
[[ "$(uname -s)" == Darwin ]] || { echo 'Core ML staging needs Xcode on macOS.' >&2; exit 2; }
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
default_model="$repo/models/mobile-depth/ios/RoomDepth.mlpackage"
model="${SPLAT_IOS_ROOM_DEPTH_PACKAGE:-$default_model}"
resources="$repo/apps/ios-native/ios/Sources/SplatCaptureNative/RoomDepth"
[[ -f "$model/Manifest.json" && -s "$model/Data/com.apple.CoreML/model.mlmodel" && -s "$model/Data/com.apple.CoreML/weights/weight.bin" ]]
if [[ "$model" == "$default_model" ]]; then
  (cd "$repo/models/mobile-depth" && shasum -a 256 -c SHA256SUMS)
fi
fingerprint="$(cd "$model" && shasum -a 256 Manifest.json Data/com.apple.CoreML/model.mlmodel \
    Data/com.apple.CoreML/weights/weight.bin | shasum -a 256 | awk '{print $1}')"
if [[ -s "$resources/RoomDepth.mlmodelc/model.mil" ]]; then
  [[ -f "$resources/SOURCE-SHA256" && "$(sed -n '1p' "$resources/SOURCE-SHA256")" == "$fingerprint" ]] || {
    echo 'Existing compiled model has no matching source fingerprint; build from a clean worktree.' >&2
    exit 2
  }
fi
if [[ ! -s "$resources/RoomDepth.mlmodelc/model.mil" ]]; then
  [[ ! -e "$resources/RoomDepth.mlmodelc" ]] || { echo 'Choose a clean release worktree for a different model.' >&2; exit 2; }
  temp="$(mktemp -d "${TMPDIR:-/tmp}/splat-ios-depth.XXXXXXXX")"
  xcrun coremlcompiler compile "$model" "$temp"
  [[ -s "$temp/$(basename "$model" .mlpackage).mlmodelc/model.mil" ]]
  mv "$temp/$(basename "$model" .mlpackage).mlmodelc" "$resources/RoomDepth.mlmodelc"
  printf '%s\n' "$fingerprint" > "$resources/SOURCE-SHA256"
  rmdir "$temp"
fi
cp "$repo/apps/android-guidance/DEPTH-ANYTHING-APACHE-2.0" "$resources/LICENSE"
printf 'Bundled local depth: %s\n' "$resources/RoomDepth.mlmodelc"
