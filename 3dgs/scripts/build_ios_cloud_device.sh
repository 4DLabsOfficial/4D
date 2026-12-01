#!/usr/bin/env bash
# Cloud-only development signing. Never embed a Team, credential or device ID.
set -euo pipefail
[[ "$(uname -s)" == Darwin ]] || { echo 'Please install the complete Xcode It’s... Mac Up to implementation.' >&2; exit 2; }
: "${IOS_TEAM_ID:?Please provide your own information through the environment variable. Apple Developer Team ID}"
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output_dir="${IOS_OUTPUT_DIR:-$repo_dir/artifacts/ios-cloud-device-$(date +%Y%m%d-%H%M%S)}"
[[ ! -e "$output_dir" ]] || { echo 'Output directory already exists. Please select a new directory and keep the previous build.' >&2; exit 2; }
mkdir -p "$output_dir"
output_dir="$(cd "$output_dir" && pwd)"
unset CAPACITOR_SERVER_URL VITE_IOS_LOCAL_FRAME_STAGE
[[ ! -e "$repo_dir/apps/ios-native/VendorCanonicalMedia/CanonicalMediaKit.xcframework" ]] || {
  echo 'Build the formal app from a worktree without the experimental media kit.' >&2; exit 2;
}
export SPLAT_RECAPTURE_TEST_APP=0 SPLAT_ROOM_GUIDE_TEST_APP=0
xcodebuild -checkFirstLaunchStatus
bash "$repo_dir/scripts/stage_ios_metric_depth.sh"
cd "$repo_dir/apps/mobile"
npm ci --ignore-scripts --no-audit --no-fund
npm run ios:sync
xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Debug \
  -destination 'generic/platform=iOS' -jobs "${IOS_BUILD_JOBS:-2}" \
  -derivedDataPath "$output_dir/device" -allowProvisioningUpdates \
  "DEVELOPMENT_TEAM=$IOS_TEAM_ID" CODE_SIGN_STYLE=Automatic build
app="$output_dir/device/Build/Products/Debug-iphoneos/App.app"
[[ -d "$app" ]]
find "$app" -name 'RoomDepth.mlmodelc' -type d -print -quit | grep -q .
[[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Info.plist")" == com.guanzhen.splatcapture.cloud ]]
codesign --verify --deep --strict --verbose=2 "$app"
ditto -c -k --sequesterRsrc --keepParent "$app" "$output_dir/SplatCapture-Cloud.app.zip"
mkdir -p "$output_dir/ipa/Payload"
ditto "$app" "$output_dir/ipa/Payload/App.app"
codesign --verify --deep --strict "$output_dir/ipa/Payload/App.app"
(cd "$output_dir/ipa" && ditto -c -k --keepParent Payload "$output_dir/SplatCapture-Cloud.ipa")
unzip -t "$output_dir/SplatCapture-Cloud.ipa" >/dev/null
echo "Signed cloud App: $app"
echo "Backup installation product: $output_dir/SplatCapture-Cloud.app.zip"
echo "Develop Signature IPA: $output_dir/SplatCapture-Cloud.ipa"
echo 'The development of signatures only applies to equipment allowed by the description document and the period of validity, not App Store/TestFlight Published.'
echo 'Scripts do not automatically unload, overwhelm, record or submit cloud reconstruction.'
