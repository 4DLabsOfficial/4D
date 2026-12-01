#!/usr/bin/env bash
set -euo pipefail

if ! command -v xcodebuild >/dev/null 2>&1; then
  echo 'Yes. Mac and Xcode 26 or updates;Linux Could not close temporary folder: %s iOS Original.' >&2
  exit 2
fi

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
unset CAPACITOR_SERVER_URL

for app in mobile-local mobile; do
  (
    cd "$repo_dir/apps/$app"
    npm ci --ignore-scripts
    npm run ios:sync
    xcodebuild -project ios/App/App.xcodeproj -scheme App \
      -destination 'generic/platform=iOS Simulator' \
      -derivedDataPath "$repo_dir/artifacts/ios-verification/$app" \
      CODE_SIGNING_ALLOWED=NO build
  )
done

simulator_id="${IOS_SIMULATOR_ID:-}"
if [[ -z "$simulator_id" ]]; then
  simulator_id="$(xcrun simctl list devices available --json | node -e '
    let body = "";
    process.stdin.on("data", value => body += value);
    process.stdin.on("end", () => {
      const devices = Object.values(JSON.parse(body).devices).flat();
      const device = devices.find(value => value.name.startsWith("iPhone") && value.state === "Booted")
        || devices.find(value => value.name.startsWith("iPhone"));
      if (!device) process.exit(2);
      process.stdout.write(device.udid);
    });
  ')"
fi

(
  cd "$repo_dir/apps/ios-native"
  xcodebuild -scheme SplatCaptureNative -destination "platform=iOS Simulator,id=$simulator_id" \
    -parallel-testing-enabled NO \
    -derivedDataPath "$repo_dir/artifacts/ios-verification/native-tests" test
)

screenshots="$repo_dir/artifacts/ios-verification/screenshots"
mkdir -p "$screenshots"
xcrun simctl bootstatus "$simulator_id" -b
for app in mobile-local mobile; do
  bundle_id=com.guanzhen.splatcapture.local
  [[ "$app" != mobile ]] || bundle_id=com.guanzhen.splatcapture.cloud
  xcrun simctl install "$simulator_id" "$repo_dir/artifacts/ios-verification/$app/Build/Products/Debug-iphonesimulator/App.app"
  xcrun simctl launch --terminate-running-process "$simulator_id" "$bundle_id"
  sleep 5
  xcrun simctl spawn "$simulator_id" launchctl list | node -e '
    let body = "";
    process.stdin.on("data", value => body += value);
    process.stdin.on("end", () => {
      const running = body.split("\n").some(line => {
        const fields = line.trim().split(/\s+/);
        return /^\d+$/.test(fields[0]) && fields.slice(2).join(" ").includes(process.argv[1]);
      });
      if (!running) { console.error("App did not remain running:", process.argv[1]); process.exit(1); }
    });
  ' "$bundle_id"
  xcrun simctl io "$simulator_id" screenshot "$screenshots/$app.png"
  # A cold WKWebView can still be loading at the first screenshot. Check again
  # after a bounded settling period; a running process alone cannot catch a white screen.
  sleep 25
  xcrun simctl io "$simulator_id" screenshot "$screenshots/$app-ready.png"
  swift "$repo_dir/scripts/check_ios_screenshot.swift" "$screenshots/$app-ready.png"
  xcrun simctl terminate "$simulator_id" "$bundle_id"
done

cd "$repo_dir"
node scripts/test_ios_bridges.mjs
node scripts/test_cloud_platform_api.mjs
node scripts/test_cloud_delete_api.mjs
node scripts/test_cloud_images_api.mjs
node scripts/test_cloud_quality_api.mjs
node scripts/test_cloud_official_contract.mjs
echo 'Simulator compiled, original unit tested, double App Start-up inspection and interface contract inspection completed; still required iPhone Photos taken and real uploaded.'
