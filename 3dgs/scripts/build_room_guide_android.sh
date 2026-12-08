#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ANDROID_HOME:?Set the Android SDK directory}"
: "${JAVA_HOME:?Set a Java 21 installation}"
export SPLAT_ROOM_METRIC_MODEL="${SPLAT_ROOM_METRIC_MODEL:-$repo_dir/models/mobile-depth/android/room-depth-v2.onnx}"
[[ "$SPLAT_ROOM_METRIC_MODEL" = /* && -f "$SPLAT_ROOM_METRIC_MODEL" ]] || exit 2
unset CAPACITOR_SERVER_URL SPLAT_GUIDANCE_ACCESS_TOKEN SPLAT_GUIDANCE_MODEL_FILE SPLAT_RECAPTURE_TEST_APP
cd "$repo_dir/apps/mobile"
npm ci --prefer-offline --ignore-scripts --no-audit --no-fund
npm run build
SPLAT_ROOM_GUIDE_TEST_APP=1 npx cap sync android
cd android
gradle_mode=()
if [[ "${SPLAT_GRADLE_OFFLINE:-0}" == 1 ]]; then gradle_mode+=(--offline); fi
./gradlew "${gradle_mode[@]}" --no-daemon --max-workers=2 \
  :splat-guidance:testDebugUnitTest :app:assembleRoomguideDebug :app:testRoomguideDebugUnitTest :app:lintRoomguideDebug
printf 'Test package: %s\n' "$repo_dir/apps/mobile/android/app/build/outputs/apk/roomguide/debug/app-roomguide-debug.apk"
printf 'Formal Cloud/Local APKs, A100 and iOS have not been replaced.\n'
