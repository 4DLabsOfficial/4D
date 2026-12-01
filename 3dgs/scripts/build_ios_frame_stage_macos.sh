#!/usr/bin/env bash
# Independent test bundle. Does not install anything or post a cloud job.
set -euo pipefail
[[ "$(uname -s)" == Darwin ]] || { echo 'Requires macOS with Xcode.' >&2; exit 2; }
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output="${IOS_OUTPUT_DIR:-$root/artifacts/ios-frames-stage-$(date +%Y%m%d-%H%M%S)}"
[[ ! -e "$output" ]] || { echo 'Use a new test output directory.' >&2; exit 2; }
mkdir -p "$output"
output="$(cd "$output" && pwd)"
bundle=com.guanzhen.splatcapture.cloud.framestage
label='SplatCapture Frame Selection Lab'
unset CAPACITOR_SERVER_URL VITE_ANDROID_LOCAL_FRAME_STAGE
export SPLAT_RECAPTURE_TEST_APP=0 SPLAT_ROOM_GUIDE_TEST_APP=0 VITE_IOS_LOCAL_FRAME_STAGE=true
xcodebuild -checkFirstLaunchStatus
bash "$root/scripts/stage_ios_metric_depth.sh"
bash "$root/scripts/build_ios_canonical_media.sh"
cd "$root/apps/mobile"
npm ci --ignore-scripts --no-audit --no-fund
npm run ios:sync
grep -Rq 'Select frames on device' ios/App/App/public/assets
grep -Rq 'frame-stage-start' ios/App/App/public/assets
sign=()
if [[ "${IOS_FRAME_STAGE_UNSIGNED:-0}" == 1 ]]; then
  sign=(CODE_SIGNING_ALLOWED=NO)
else
  : "${IOS_TEAM_ID:?Set IOS_TEAM_ID to your Apple Developer team.}"
  sign=("DEVELOPMENT_TEAM=$IOS_TEAM_ID" CODE_SIGN_STYLE=Automatic)
  if [[ "${IOS_ALLOW_PROVISIONING_UPDATES:-0}" == 1 ]]; then sign+=(-allowProvisioningUpdates); fi
fi
build_args=(-destination 'generic/platform=iOS' -jobs "${IOS_BUILD_JOBS:-2}" -derivedDataPath "$output/device")
if [[ -n "${IOS_SPM_CACHE_DIR:-}" ]]; then
  [[ -s "$IOS_SPM_CACHE_DIR/workspace-state.json" ]] || { echo 'Resolved Swift packages not found.' >&2; exit 2; }
  build_args+=(-clonedSourcePackagesDirPath "$IOS_SPM_CACHE_DIR" -disableAutomaticPackageResolution -skipPackageUpdates)
fi
xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Release \
  "${build_args[@]}" "${sign[@]}" \
  "PRODUCT_BUNDLE_IDENTIFIER=$bundle" "SPLAT_CAPTURE_DISPLAY_NAME=$label" \
  MARKETING_VERSION=1.7.30 CURRENT_PROJECT_VERSION=50 build
app="$output/device/Build/Products/Release-iphoneos/App.app"
[[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Info.plist")" == "$bundle" ]]
[[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleDisplayName' "$app/Info.plist")" == "$label" ]]
if [[ "${IOS_FRAME_STAGE_UNSIGNED:-0}" == 1 ]]; then
  printf 'Unsigned device build: %s\n' "$app"
  exit 0
fi
codesign --verify --deep --strict "$app"
mkdir -p "$output/ipa/Payload"
ditto "$app" "$output/ipa/Payload/App.app"
(cd "$output/ipa" && ditto -c -k --keepParent Payload "$output/SplatCapture-Cloud-Frame-Stage.ipa")
unzip -t "$output/SplatCapture-Cloud-Frame-Stage.ipa" >/dev/null
printf 'Signed standalone test IPA: %s\n' "$output/SplatCapture-Cloud-Frame-Stage.ipa"
