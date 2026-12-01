#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ANDROID_HOME:?Set the Android SDK directory}"
: "${JAVA_HOME:?Set a Java 21 installation}"
export SPLAT_ROOM_METRIC_MODEL="${SPLAT_ROOM_METRIC_MODEL:-$repo_dir/models/mobile-depth/android/room-depth-v2.onnx}"
[[ -s "$SPLAT_ROOM_METRIC_MODEL" ]] || { echo 'Verified room-depth-v2.onnx not found.' >&2; exit 2; }
unset CAPACITOR_SERVER_URL SPLAT_GUIDANCE_ACCESS_TOKEN SPLAT_RECAPTURE_TEST_APP SPLAT_ROOM_GUIDE_TEST_APP VITE_PLATFORM_API_BASE_URL
unset VITE_ANDROID_LOCAL_FRAME_STAGE VITE_IOS_LOCAL_FRAME_STAGE
cd "$repo_dir/apps/mobile"
npm ci --prefer-offline --ignore-scripts --no-audit --no-fund
npm run build
npx cap sync android
cd android
./gradlew --no-daemon --max-workers=2 \
  :splat-guidance:testDebugUnitTest :app:testProductionDebugUnitTest :app:assembleProductionDebug :app:lintProductionDebug
printf 'Formal Cloud package: %s\n' "$repo_dir/apps/mobile/android/app/build/outputs/apk/production/debug/app-production-debug.apk"
