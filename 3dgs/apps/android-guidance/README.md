# Offline Mobile AI Depth Preview

Cloud and local Android Apps share this guidance module; iOS uses Core ML with
the same model weights. Neither preview needs third-party authorization,
platform tokens, or runtime downloads. A100 behavior is unchanged.

- Inputs: RGB, intrinsics, timestamps, and poses. Bundled Depth Anything V2 Small
  indoor metric depth is the sole depth source. ARCore supplies camera/tracking,
  not Depth or sparse points, and there is no two-frame-parallax fallback.
  A single frame predicts depth without requiring initial translation.
- Back-project depth with camera poses, constrain scale using overlap, suppress
  obvious conflicts/depth edges, and accumulate background voxels. Initial voxel
  size2.5cm, at most22,000 rendered points, with XYZ/RGBA/normals/voxel size.
  Existing preview consumes XYZ/RGBA; normals are estimated from neighbors on
  reading, with zero for unknown. This does not claim SDK-internal equivalence.
- Keep capture UI, panorama counters,1080p/4K choices, and Camera2 -> MediaRecorder
  original-frame recording. Point clouds are not recorded, uploaded, or used by A100.
- Spatial preview requires no external authorization or network requests. Devices need ARCore/Google Play
  Services for AR. The offline experiment launcher needs no platform account;
  normal cloud history/upload still requires one.
- Inference runs in private `:room_depth`. Start recording before submitting
  inference. Crashes/timeouts preserve the existing preview or show unavailable;
  recording continues. Compatibility mode records/guides without substitute clouds.
- Logs distinguish latency, accepted/overlap/display points without images or
  accounts. Monocular estimates are not measured depth or final 3DGS quality.

From3dgs run `bash scripts/build_room_guide_android.sh` with Java21/Android SDK.
Package `com.guanzhen.splatcapture.cloud.roomguide.offline` coexists with production.
Default ABI is ARM64; emulator builds can pass `-PsplatRoomPreviewAbis=x86_64`.
Device acceptance: airplane-mode cold start, stationary panorama, translated
orbit, accumulated/enlarged preview, and gallery video. Separately check4K
resolution/FPS/drops/heat and SharedCamera compatibility without depth.

iOS uses ARKit RGB/intrinsics/poses and AVAssetWriter original video.
`scripts/export_ios_metric_depth.py` converts the same checkpoint to336x252
Core ML FP16. Production builds bundle both checked-in assets, verified against
[SHA256SUMS](../../models/mobile-depth/SHA256SUMS).
Explicit overrides are SPLAT_ROOM_METRIC_MODEL and SPLAT_IOS_ROOM_DEPTH_PACKAGE.
`scripts/stage_ios_metric_depth.sh` precompiles Core ML under Xcode;
`scripts/check_ios_metric_depth.swift` compares against FP32 export references.

## Experimental Model Build

Original weights: [Depth Anything V2 Metric Hypersim Small](https://huggingface.co/depth-anything/Depth-Anything-V2-Metric-Hypersim-Small),
Apache-2.0. Conversion uses the same author's Transformers checkpoint pinned to
8078d68a9c75a972131914f6afd0c1723be0da7f. Download config.json/model.safetensors and run
`python scripts/export_android_metric_depth.py CHECKPOINT_DIR room-depth-v2.onnx`.
Export used Python3.11, PyTorch2.4.1, Transformers4.57.3, ONNX1.16.0,
ONNX Runtime1.23.2, Safetensors0.7.0, NumPy2.2.6.

Fixed RGB336x252 input; dynamic INT8 linear layers. Bundled quantized SHA256:
`d99de1dab2faa41ddc19fef7e46c11e9dcf1780e618a568089a931d0f98bc55c`.
Point SPLAT_ROOM_METRIC_MODEL at it. Model/license/notice ship in APK; no runtime preview-model downloads.
At most one inference and two operator threads.
See [license](DEPTH-ANYTHING-APACHE-2.0), [NOTICE](ROOM-DEPTH-NOTICE.txt), and
[iOS notice](../ios-native/ios/Sources/SplatCaptureNative/RoomDepth/NOTICE).
Original checkpoint SHA256:
`e990eb82fbf11b05b7813261196a2b841bdcf5a05f64396724a8987fa90504a3`.
No second original checkpoint download is necessary. ARCore client SDK1.47.0
uses a separately installed system service; production capture checks it and
does not fall back to ordinary recording.

Release mapped models and SessionOptions only after closing the ONNX session.
Android runtime is pinned to1.22.0:1.23.2 ARM64 entered SME on SM8850 and SIGILLed.
Runtime replacement does not alter weights/input/cloud algorithm.
OfflineMetricWorkerTest verifies two real inferences and cloud generation.
Forced-process-termination injection runs only on the experiment emulator.
The experiment's AI model self-test uses a fixed image through the same child
process/fusion, without camera calls or saving images; results never enter scans.
