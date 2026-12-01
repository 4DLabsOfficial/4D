# SplatCapture Cloud iOS Installer Record

**Internal IPA binaries are excluded from this public repository.**

- SplatCapture-Cloud-1.7.24-43.ipa:version1.7.24/build43,bundle
  com.guanzhen.splatcapture.cloud.
- Post-capture3D preview up to1M points,realtime up to100K;preview pauses
  recording and gap filling resumes the same MP4 without auto-upload. ARKit
  poses/offline Core ML remain;new photo reconstruction requires at least20 images.
- Apple Development signing,registered-profile devices only;not App Store,
  TestFlight,or enterprise distribution and not universally installable.
- Recorded profile expires2026-11-30 13:00:22 China time;resign after expiry.
  Later builds follow their actual profiles.
- Internal package contains public signing certificate/device provisioning,
  not signing private keys,Apple passwords,platform or algorithm tokens.

Connect a registered iPhone to Mac. In Xcode use Window ->Devices and Simulators
->Installed Apps ->+ to select the privately supplied IPA,or Apple Configurator.
Enable Developer Mode/trust personally as prompted. Do not uninstall old data
just to install. New devices require renewed signing/build,not filename changes.

Retained checksums:SHA256SUMS;on Mac run shasum -a256 -c SHA256SUMS when the
authorized binary is available. Historical internal builds:1.7.19/build38 and
1.7.17/build36.

Set IOS_TEAM_ID and run bash scripts/build_ios_cloud_device.sh on Mac. Default
build validates/compiles ../../models/mobile-depth/ios/RoomDepth.mlpackage.
See ../../docs/ios-cloud-m1.md and ../../apps/android-guidance/README.md.
