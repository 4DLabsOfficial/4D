#!/usr/bin/env bash
# Independent Android cloud test package; never installs or submits a job.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ANDROID_HOME:?Set the Android SDK directory.}"
: "${JAVA_HOME:?Set a Java 21 installation.}"
output="${ANDROID_FRAME_STAGE_OUTPUT_DIR:-$root/artifacts/android-frames-stage-$(date +%Y%m%d-%H%M%S)}"
[[ ! -e "$output" ]] || { echo 'Use a new test output directory.' >&2; exit 2; }
mkdir -p "$output"
output="$(realpath "$output")"
export SPLAT_ROOM_METRIC_MODEL="${SPLAT_ROOM_METRIC_MODEL:-$root/models/mobile-depth/android/room-depth-v2.onnx}"
[[ -s "$SPLAT_ROOM_METRIC_MODEL" ]] || { echo 'Verified room-depth-v2.onnx not found.' >&2; exit 2; }
unset CAPACITOR_SERVER_URL SPLAT_GUIDANCE_ACCESS_TOKEN SPLAT_RECAPTURE_TEST_APP SPLAT_ROOM_GUIDE_TEST_APP VITE_PLATFORM_API_BASE_URL VITE_IOS_LOCAL_FRAME_STAGE
export VITE_ANDROID_LOCAL_FRAME_STAGE=true
bash "$root/scripts/build_android_canonical_media.sh"
cd "$root/apps/mobile"
if [[ ! -x node_modules/.bin/vite ]]; then npm ci --prefer-offline --ignore-scripts --no-audit --no-fund; fi
npm run build
npx cap sync android
rg -q --files-with-matches 'Select frames on device' android/app/src/main/assets/public/assets
cd android
tasks=(:splat-guidance:testDebugUnitTest :app:testFramestageDebugUnitTest :app:assembleFramestageDebug :app:lintFramestageDebug)
if [[ "${SPLAT_FRAME_STAGE_DEVICE_TESTS:-0}" == 1 ]]; then tasks+=(:app:assembleFramestageDebugAndroidTest); fi
./gradlew --no-daemon --max-workers=3 "-PsplatFrameStageAbis=${SPLAT_FRAME_STAGE_ABIS:-arm64-v8a}" "${tasks[@]}"
apk="$output/SplatCapture-Cloud-Frame-Stage.apk"
cp app/build/outputs/apk/framestage/debug/app-framestage-debug.apk "$apk"
cp app/build/canonical-media/assets/third-party/COPYING.FFmpeg.LGPLv2.1 "$output/"
printf 'Standalone Android test APK: %s\n' "$apk"
