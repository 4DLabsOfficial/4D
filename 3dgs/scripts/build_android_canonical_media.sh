#!/usr/bin/env bash
# Test-only FFmpeg subset, built from the same pinned source as the iOS kit.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${ANDROID_NDK_HOME:?Set the Android NDK directory.}"
: "${SPLAT_FFMPEG_SOURCE_ARCHIVE:?Set the path to the official FFmpeg 6.1.1 tar.xz.}"
archive="$(realpath "$SPLAT_FFMPEG_SOURCE_ARCHIVE")"
sha_expected=8684f4b00f94b85461884c3719382f1261f0d9eb3d59640a1f4ac0873616f968
printf '%s  %s\n' "$sha_expected" "$archive" | sha256sum --check --status
llvm="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/linux-x86_64/bin"
[[ -x "$llvm/llvm-ar" ]] || { echo 'Missing Linux Android NDK toolchain.' >&2; exit 2; }
shared="$root/apps/ios-native/canonical-media"
bridge="$root/apps/mobile/android/canonical-media/FrameStageJNI.c"
output="$root/apps/mobile/android/app/build/canonical-media"
IFS=, read -r -a abis <<< "${SPLAT_FRAME_STAGE_ABIS:-arm64-v8a}"
work="${SPLAT_FRAME_NATIVE_BUILD_DIR:-$(mktemp -d)}"
mkdir -p "$work" "$output/jniLibs" "$output/assets/third-party"
work="$(realpath "$work")"
for abi in "${abis[@]}"; do
  case "$abi" in
    arm64-v8a) arch=aarch64; triplet=aarch64-linux-android ;;
    x86_64) arch=x86_64; triplet=x86_64-linux-android
      command -v nasm >/dev/null || { echo 'NASM is required for x86_64 parity.' >&2; exit 2; } ;;
    *) echo "Unsupported ABI: $abi" >&2; exit 2 ;;
  esac
  cc="$llvm/${triplet}24-clang"
  destination="$output/jniLibs/$abi"
  key="$( (sha256sum "$shared/CanonicalMediaKit.c" "$shared/CanonicalMediaKit.h" "$bridge" "$0"; "$cc" --version; printf '%s\n' "$sha_expected") | sha256sum | cut -d' ' -f1)"
  if [[ -s "$destination/libsplat_canonical_video.so" && -s "$output/assets/third-party/COPYING.FFmpeg.LGPLv2.1" &&
        -f "$output/$abi.key" && "$(<"$output/$abi.key")" == "$key" ]]; then continue; fi
  build="$(mktemp -d "$work/$abi.XXXXXXXX")"
  tar -xJf "$archive" --strip-components=1 -C "$build"
  (
    cd "$build"
    ./configure --prefix="$build/install" --enable-cross-compile --arch="$arch" --target-os=android \
      --cc="$cc" --ar="$llvm/llvm-ar" --nm="$llvm/llvm-nm" --ranlib="$llvm/llvm-ranlib" --strip="$llvm/llvm-strip" \
      --enable-pic --disable-programs --disable-everything --disable-autodetect --disable-network --disable-doc --disable-debug \
      --disable-gpl --disable-nonfree --disable-avdevice --disable-postproc --disable-iconv \
      --enable-decoder=h264,hevc --enable-demuxer=mov --enable-encoder=mjpeg \
      --enable-parser=h264,hevc --enable-protocol=file --enable-filter=scale,format,transpose,hflip,vflip,setsar
    make -j "${ANDROID_NATIVE_JOBS:-8}"
    make install
    "$cc" -shared -fPIC -O3 -Wall -Wextra -Wno-deprecated-declarations \
      -I"$build/install/include" -I"$shared" "$shared/CanonicalMediaKit.c" "$bridge" \
      -Wl,-z,max-page-size=16384 -Wl,-z,common-page-size=16384 -Wl,--no-undefined -Wl,--exclude-libs,ALL \
      -Wl,-soname,libsplat_canonical_video.so -Wl,--start-group \
      "$build/install/lib/"lib{avformat,avfilter,avcodec,swscale,swresample,avutil}.a \
      -Wl,--end-group -lm -o "$build/libsplat_canonical_video.so"
    "$llvm/llvm-strip" --strip-unneeded "$build/libsplat_canonical_video.so"
    mkdir -p "$destination"
    install -m 755 "$build/libsplat_canonical_video.so" "$destination/libsplat_canonical_video.so"
    install -m 644 COPYING.LGPLv2.1 "$output/assets/third-party/COPYING.FFmpeg.LGPLv2.1"
    printf '%s\n' "$key" > "$output/$abi.key"
  )
done
