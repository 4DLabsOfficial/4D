#!/usr/bin/env bash
# Development-only LGPL subset: local MOV/MP4, H.264/HEVC, libav filters, MJPEG.
# The pinned release is used for parity. Review maintenance/licensing before distribution.
set -euo pipefail
[[ "$(uname -s)" == Darwin ]] || { echo 'This build requires macOS and Xcode.' >&2; exit 2; }
: "${SPLAT_FFMPEG_SOURCE_ARCHIVE:?Path to the official FFmpeg 6.1.1 tar.xz is required.}"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
native="$repo/apps/ios-native"
out="$native/VendorCanonicalMedia/CanonicalMediaKit.xcframework"
sha_expected=8684f4b00f94b85461884c3719382f1261f0d9eb3d59640a1f4ac0873616f968
[[ "$(shasum -a 256 "$SPLAT_FFMPEG_SOURCE_ARCHIVE" | awk '{print $1}')" == "$sha_expected" ]] || {
  echo 'Unexpected FFmpeg source fingerprint.' >&2; exit 2;
}
key="$( (cd "$native/canonical-media" && shasum -a 256 CanonicalMediaKit.c CanonicalMediaKit.h; printf '%s\n' "$sha_expected"; xcrun xcodebuild -version) | shasum -a 256 | cut -d' ' -f1)"
stamp="$native/VendorCanonicalMedia/SOURCE-KEY"
if [[ -d "$out" ]]; then
  [[ -f "$stamp" && "$(cat "$stamp")" == "$key" ]] || { echo 'Use a fresh worktree for this changed native kit.' >&2; exit 2; }
  exit 0
fi
temp="$(mktemp -d "${TMPDIR:-/tmp}/splat-media-kit.XXXXXXXX")"
mkdir "$temp/ffmpeg" "$temp/headers"
tar -xJf "$SPLAT_FFMPEG_SOURCE_ARCHIVE" --strip-components=1 -C "$temp/ffmpeg"
cp "$native/canonical-media/CanonicalMediaKit.h" "$temp/headers/"
printf 'module CanonicalMediaKit { header "CanonicalMediaKit.h" export * }\n' > "$temp/headers/module.modulemap"
sdk="$(xcrun --sdk iphoneos --show-sdk-path)"
cc="$(xcrun --sdk iphoneos --find clang)"
arch='-arch arm64 -miphoneos-version-min=15.0'
cd "$temp/ffmpeg"
./configure --prefix="$temp/install" --enable-cross-compile --arch=aarch64 --target-os=darwin \
  --cc="$cc" --sysroot="$sdk" --extra-cflags="$arch" --extra-ldflags="$arch" \
  --disable-programs --disable-everything --disable-autodetect --disable-network --disable-doc --disable-debug \
  --disable-gpl --disable-nonfree --disable-avdevice --disable-postproc --disable-iconv \
  --enable-decoder=h264,hevc --enable-demuxer=mov --enable-encoder=mjpeg \
  --enable-parser=h264,hevc --enable-protocol=file \
  --enable-filter=scale,format,transpose,hflip,vflip,setsar
make -j "${IOS_BUILD_JOBS:-4}"
make install
"$cc" $arch -isysroot "$sdk" -O3 -Wno-deprecated-declarations -I"$temp/install/include" \
  -c "$native/canonical-media/CanonicalMediaKit.c" -o "$temp/CanonicalMediaKit.o"
xcrun libtool -static -o "$temp/libCanonicalMediaKit.a" "$temp/CanonicalMediaKit.o" \
  "$temp/install/lib/libavformat.a" "$temp/install/lib/libavfilter.a" "$temp/install/lib/libavcodec.a" \
  "$temp/install/lib/libswscale.a" "$temp/install/lib/libswresample.a" "$temp/install/lib/libavutil.a"
mkdir -p "$(dirname "$out")"
xcodebuild -create-xcframework -library "$temp/libCanonicalMediaKit.a" -headers "$temp/headers" -output "$out"
cp "$temp/ffmpeg/COPYING.LGPLv2.1" "$native/VendorCanonicalMedia/"
printf '%s\n' "$key" > "$stamp"
printf 'Built canonical development kit: %s\nBuild files: %s\n' "$out" "$temp"
