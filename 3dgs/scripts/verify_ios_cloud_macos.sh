#!/usr/bin/env bash
set -euo pipefail

[[ "$(uname -s)" == Darwin ]] || { echo 'Clouds iOS Native validation needs Mac And complete. Xcode.' >&2; exit 2; }
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output_dir="${IOS_OUTPUT_DIR:-$repo_dir/artifacts/ios-cloud-verification}"
jobs="${IOS_BUILD_JOBS:-2}"
mkdir -p "$output_dir"
unset CAPACITOR_SERVER_URL
export SPLAT_RECAPTURE_TEST_APP=0 SPLAT_ROOM_GUIDE_TEST_APP=0
xcodebuild -checkFirstLaunchStatus
bash "$repo_dir/scripts/stage_ios_metric_depth.sh"

# Only the cloud app is synced/built; no local app installation is required.
(
  cd "$repo_dir/apps/mobile"
  npm ci --ignore-scripts --no-audit --no-fund
  npm run ios:sync
  xcodebuild -project ios/App/App.xcodeproj -scheme App -jobs "$jobs" \
    -destination 'generic/platform=iOS Simulator' \
    -derivedDataPath "$output_dir/simulator" CODE_SIGNING_ALLOWED=NO build
)

simulator_id="${IOS_SIMULATOR_ID:-}"
if [[ -z "$simulator_id" ]]; then
  simulator_id="$(xcrun simctl list devices available --json | node -e '
    let body = "";
    process.stdin.on("data", value => body += value);
    process.stdin.on("end", () => {
      const devices = Object.values(JSON.parse(body).devices).flat();
      const phone = devices.find(d => d.name.startsWith("iPhone") && d.state === "Booted")
        || devices.find(d => d.name.startsWith("iPhone"));
      if (!phone) { console.error("No available iPhone Simulator, please. Xcode Install iOS Simulator."); process.exit(2); }
      process.stdout.write(phone.udid);
    });
  ')"
fi
if ! xcrun simctl list devices booted | grep -Fq "$simulator_id"; then
  xcrun simctl boot "$simulator_id"
fi
xcrun simctl bootstatus "$simulator_id" -b
(
  cd "$repo_dir/apps/ios-native"
  xcodebuild -scheme SplatCaptureNative -jobs "$jobs" \
    -destination "platform=iOS Simulator,id=$simulator_id" \
    -parallel-testing-enabled NO -derivedDataPath "$output_dir/native-tests" test
)
xcrun simctl install "$simulator_id" "$output_dir/simulator/Build/Products/Debug-iphonesimulator/App.app"
xcrun simctl launch --terminate-running-process "$simulator_id" com.guanzhen.splatcapture.cloud
sleep 15
xcrun simctl spawn "$simulator_id" launchctl list | node -e '
  let body = "";
  process.stdin.on("data", value => body += value);
  process.stdin.on("end", () => {
    if (!body.split("\n").some(line => /^\d+\s/.test(line.trim())
      && line.includes("com.guanzhen.splatcapture.cloud"))) process.exit(1);
  });
'
# Multi-display simulators can default to an inactive secondary framebuffer.
xcrun simctl io "$simulator_id" screenshot --display="${IOS_SIMULATOR_DISPLAY:-primary}" "$output_dir/cloud-login.png"
swift "$repo_dir/scripts/check_ios_screenshot.swift" "$output_dir/cloud-login.png"

if [[ "${IOS_VERIFY_DEVICE_BUILD:-1}" == 1 ]]; then
  (
    cd "$repo_dir/apps/mobile"
    xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Release -jobs "$jobs" \
      -destination 'generic/platform=iOS' -derivedDataPath "$output_dir/device-unsigned" \
      CODE_SIGNING_ALLOWED=NO build
  )
fi
cd "$repo_dir"
node scripts/test_ios_bridges.mjs --cloud-only
node scripts/test_ios_cloud_scope.mjs
node scripts/test_ios_trajectory.mjs
node scripts/test_ios_indoor.mjs
if command -v google-chrome >/dev/null 2>&1; then node scripts/test_ios_viewport.mjs; fi
for check in platform_api delete_api images_api quality_api official_contract progress_api progress_identity rerun_api rerun_cache recapture_progress; do
  node "scripts/test_cloud_$check.mjs"
done
node scripts/test_display_timing.mjs
echo "Clouds iOS Compile/Simulator and contract validation completed: $output_dir"
echo 'Unsigned genuine structures cannot be directly installed; filming, albuming, real uploading and model interaction still required iPhone Receiving and Inspection.'
