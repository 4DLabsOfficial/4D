# Stage4 Implementation and Measured Conclusions

Implementation/testing finished2026-09-27. This is a test delivery, not a
promise that every scene meets visual-quality requirements.

## Delivered

- Independent stage4 from stage3; online App/API use durable per-stage queues.
- GPUs0-5 only: two-GPU WorldMirror up to64 images; elastic1-2 GPU SfM on4/5;
  gsplat0-3,four cards xbatch2 x10K. Oldest ready accepted work starts first,
  with cross-job stage concurrency.
- App supports multiple photos/ZIP, treating photos as already extracted;
  platform cloud contract remains MP4 in this historical batch.
- Processing/wait/total are separate and overlaps unioned. Timing changes never
  rewrite original artifacts.

## Scope and Results

18 original video records and31 photo groups/10,067 images:49 input records,
including historical short/long/8K phone videos, ARKitScenes/ADVIO, Mip-NeRF360,
Tanks/DeepBlending, and MuSHRoom.54 API attempts include one failed retry and
four compatibility regressions:53 completed, one original failure retained.
Every input has a successful attempt. Bytes/order identify48 groups, not49
independent real scenes.

All53 artifact sets passed full SHA/format/Range. Local MP4/summary rehash,
complete decoding/timeline passed. Full PLY CPU scans validated153,777,790
Gaussians. Each preview received12-view manual sampling, with same-name source
comparison for anomalies. Full PLY/SOG mainly stayed server-side, not all local.

- Original Activity-short failure was fully retried with identical input, but
  its first28/84 images remain unregistered: coverage is incomplete.
- Null-photo-FPS compatibility fix worked in four real regressions, enabling
  complete aligned WorldMirror initialization.
- Kokko quality became clearly worse:356/428 registration unchanged, fitting
  PSNR30.665 ->25.210. Same source49/encoded210 is sharp in input/old render but
  badly blurred in the new render. Alignment success is not quality improvement.
- Stump and other indoor/public datasets show ghosting, stretching, blur, or
  missing views. No frames/results were removed to manufacture success.
- All PSNR/SSIM are training-view subsets, not held-out; different subsets,
  nativeWM64, and full-SfM results are not directly rankable.

Median processing: videos16m54s (18 runs), photos20m39s (35 successes including
regressions), excluding queues. This is not a fixed stage3 speedup claim.
CPU/IO/reservations can still idle GPUs.535 started stages had no forbidden-card,
overlap, dependency, or oldest-ready violation; training starts were monotonic.

## Verification and Deployment

- All189 backend tests passed with real user-systemd checks. Orchestration uses
  expensive-model fixtures; the54 real jobs provide GPU evidence separately.
- Android build,six unit tests,lint,signature,emulator upgrade/native picker
  passed. Native two-image ZIP/TUS ready and301-image full reconstruction were
  verified, not per-device/4GB-upload certification.
- Package /home/developer/SplatCapture-stage4-1.3.1.apk,code16,SHA256
  4bd4a4604ee9d169408f962b4033156b5e9c3576d5273fc0a67ad4d4161aabbc;
  old package retained. HTTP/debug research package, not secure production release.
- After draining, only coordinator206910 ->1251171 reloaded. Source/heartbeat/
  GPUs0-5 verified;540 historical stages and fixed-SHA algorithm unchanged.
  API/algorithm tasks did not restart. Startup diagnostics were actually loaded,
  not just copied into source.
-54 online timing records passed; no active reconstruction. Local collector
  exited0 after full artifact checks.

Local delivery root /home/developer/stage4_online_benchmark_20260926/: FINAL_REPORT.md,
latest-results.md/csv,preview-index.html,visual-review.md,
image-alignment-regression-results.md,completion-audit.md,deliverable-audit.json,
scheduler-audit.json,coordinator-reload-final.json,and53 verified-previews/<job>/.
Remote audit /data/3dgs/3dgs_experiments/benchmark_expansion_20260926/; artifacts
/data/3dgs/3dgs_app/jobs/<job>/results/. App/API ingress unchanged.
Further quality research must be separate from this sealed batch; more
WorldMirror inputs were not proven to generally improve quality.
