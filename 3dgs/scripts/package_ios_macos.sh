#!/usr/bin/env bash
set -euo pipefail

if ! command -v xcodebuild >/dev/null 2>&1; then
  echo 'Sign to pack. Mac and Xcode.' >&2
  exit 2
fi

: "${IOS_TEAM_ID:?Please provide Apple Developer Team ID}"
: "${IOS_EXPORT_OPTIONS:?Please, outside the warehouse. ExportOptions.plist Path}"
[[ -f "$IOS_EXPORT_OPTIONS" ]] || { echo 'ExportOptions.plist It doesn’t exist.' >&2; exit 2; }
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export_options="$(cd "$(dirname "$IOS_EXPORT_OPTIONS")" && pwd)/$(basename "$IOS_EXPORT_OPTIONS")"
output_dir="${IOS_OUTPUT_DIR:-$repo_dir/artifacts/ios-$(date +%Y%m%d-%H%M%S)}"
[[ ! -e "$output_dir" ]] || { echo 'Output directory already exists, please select a new one IOS_OUTPUT_DIR, avoid covering existing products.' >&2; exit 2; }
mkdir -p "$output_dir"
unset CAPACITOR_SERVER_URL

for variant in Local Cloud; do
  app=mobile-local
  [[ "$variant" != Cloud ]] || app=mobile
  (
    cd "$repo_dir/apps/$app"
    npm ci --ignore-scripts
    npm run ios:sync
    xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Release \
      -destination 'generic/platform=iOS' -archivePath "$output_dir/SplatCapture-$variant.xcarchive" \
      "DEVELOPMENT_TEAM=$IOS_TEAM_ID" archive
    xcodebuild -exportArchive -archivePath "$output_dir/SplatCapture-$variant.xcarchive" \
      -exportOptionsPlist "$export_options" -exportPath "$output_dir/$variant"
    ipas=("$output_dir/$variant"/*.ipa)
    [[ ${#ipas[@]} -eq 1 && -f "${ipas[0]}" ]] || {
      echo "${variant} Version not produced only IPACheck it out. Xcode Export log." >&2
      exit 2
    }
    cp "${ipas[0]}" "$output_dir/SplatCapture-$variant.ipa"
  )
done

echo "Two signatures: $output_dir/SplatCapture-Local.ipa and $output_dir/SplatCapture-Cloud.ipa"
echo 'Ad Hoc The equipment to be registered;TestFlight Uploading App Store Connect.'
