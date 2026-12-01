# SplatCapture Cloud Android Installers

**Binary installers are intentionally excluded from this public repository.**
The following is the retained internal-release record, not a public download.

SplatCapture-Cloud-1.6.34.apk:build74,93.53MiB,package
com.guanzhen.splatcapture.cloud,same signature as older cloud releases and
universal four-ABI build. ARCore supplies poses and bundled Depth Anything V2
Small predicts depth for local fused point clouds. No platform depth,
or sparse points. Original recording,gallery import,and platform reconstruction
are unchanged.

No startup prompt. Capture checks ARCore/Google Play Services for AR; installed
enters guidance,missing/outdated offers official install/update or cancellation.
Unsupported devices can import gallery video. Cloud has no ordinary-camera
fallback. ARCore is not bundled in the APK.

SHA256SUMS records internal checksums; authorized internal builds/installations
only,no signing private keys or platform credentials.1.6.34 adds post-capture3D
preview(up to1M points),coverage colors,gap filling,and up to100K realtime points.
Preview pauses recording; continuing resumes the same MP4 without automatic
upload. New photo reconstruction still requires at least20 images.

From3dgs run bash scripts/build_cloud_android.sh with ANDROID_HOME and Java21
JAVA_HOME. Default checked-in ONNX is ../../models/mobile-depth/android/room-depth-v2.onnx,
SHA256-verified at build. Upgrades need the same private signing key,not derivable
from this repository. See ../../apps/android-guidance/README.md.

## ARCore System Component Backup

The internal ARCore-1.57.262640083.apk backup was70.08MiB,package
com.google.ar.core,versionCode262640083,extracted from a phone without modification
or resigning. Signature Schemev2/v3 verified Google Inc.;checksum in SHA256SUMS.
This binary is omitted publicly and was never embedded in SplatCapture. App
official-store installation is unchanged. Use supported physical Android devices,
not x86 emulators;device/ARCore determine compatibility/updates. Working existing
versions do not require reinstall/downgrade.
