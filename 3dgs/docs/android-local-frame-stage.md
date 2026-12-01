# Android local frame selection (stage)

The separate debug app `com.guanzhen.splatcapture.cloud.framestage` is labeled `SplatCapture Frame Selection Lab`. It can coexist with the production cloud app. Its guided capture offers **Sweep Up and Down** and **Scan Along the Walls**, with an animated demo before each step. It retains the live depth preview and the dense post-capture review. The experiment does not change A100, the cloud API, or recapture.

After capturing or selecting an MP4 for a new reconstruction, choose **Select frames on device**. Decode and rank locally, then write up to 1,200 JPEGs plus `frame-timestamps.json` to a ZIP. The UI lets you explicitly submit the ZIP through the existing image-dataset API or submit the unchanged original MP4. Nothing uploads when scoring or exporting. A ZIP can be larger than its source MP4. JPEG export is not lossless.

The JNI module uses exactly the same `CanonicalMediaKit.c` as the iOS canonical build (FFmpeg 6.1.1, H.264/HEVC MP4, display-matrix orientation, 512-pixel scoring, JPEG Q2 and maximum long edge 1920). Android's container-duration reader is only for progress, not frame selection. Android's Best-N uses the same window, gap and tie-breaking rules as the pinned A100 reference. Unsupported input, such as HDR PQ/HLG, is rejected rather than silently switching algorithms. The original video remains available.

## Build and verify

On a Linux x86-64 build machine with JDK 21, the Android SDK and NDK, set `JAVA_HOME`, `ANDROID_HOME`, `ANDROID_NDK_HOME` and `SPLAT_FFMPEG_SOURCE_ARCHIVE` to the official FFmpeg 6.1.1 tarball. Run `bash scripts/build_android_frame_stage.sh` from the `3dgs` project. The script validates the FFmpeg SHA-256, builds the separate native library, and runs the APK build, unit tests and lint. Output is a standalone debug APK, not a production package.

Default ABI: `arm64-v8a`. For an x86_64 simulator build, set `SPLAT_FRAME_STAGE_ABIS=arm64-v8a,x86_64` and provide NASM. Set `SPLAT_FRAME_STAGE_DEVICE_TESTS=1` to also build the offline instrumentation APK. `AndroidCanonicalFrameStageTest` uses an MP4 from its target app's private files via `-e source <filename>.mp4`; it does not make network calls. Compare the ZIP manifest against A100 using `scripts/tests/verify_ios_canonical_frame_plan.py <a100-plan.json> <frame-timestamps.json>`.

The APK bundles the LGPL 2.1 notice; the shared object uses the LGPL-only FFmpeg build. Keep the pinned source and build instructions available for the test package and review applicable distribution requirements before shipping publicly.
