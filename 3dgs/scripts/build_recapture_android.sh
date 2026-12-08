#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ANDROID_HOME:?Set the Android SDK directory}"
: "${JAVA_HOME:?Set a Java 21 installation}"
export SPLAT_ROOM_METRIC_MODEL="${SPLAT_ROOM_METRIC_MODEL:-$repo_dir/models/mobile-depth/android/room-depth-v2.onnx}"
[[ -s "$SPLAT_ROOM_METRIC_MODEL" ]] || { echo 'Verified room-depth-v2.onnx not found.' >&2; exit 2; }
unset CAPACITOR_SERVER_URL SPLAT_GUIDANCE_ACCESS_TOKEN
cd "$repo_dir/apps/mobile"
npm ci --offline --ignore-scripts --no-audit --no-fund
npm run build -- --mode recapture --outDir dist-recapture
SPLAT_RECAPTURE_TEST_APP=1 npx cap sync android
cd android
./gradlew --no-daemon --max-workers=2 \
  assembleRecaptureDebug testRecaptureDebugUnitTest
printf 'Experimental APK: %s\n' "$repo_dir/apps/mobile/android/app/build/outputs/apk/recapture/debug/app-recapture-debug.apk"
printf 'The formal SplatCapture-Cloud.apk was not replaced.\n'
